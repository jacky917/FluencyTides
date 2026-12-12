import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate, useNavigationType, useSearchParams, type NavigateOptions } from 'react-router-dom'
import { toast } from 'sonner'
import { FluencyTidesAPI } from '../api/client'
import { describeApiError, retryTransient } from '../lib/apiError'
import {
  BROWSE_PAGE_SIZE,
  CARD_VIEW_FULL,
  CARD_VIEW_PARAM,
  parseBrowseParams,
  pickNoteCard,
  pushTrail,
  readRememberedSearch,
  searchToRemember,
  writeRememberedSearch,
  type CardSide,
} from '../lib/cardBrowse'
import { isBackNavigation, type BackState } from '../lib/cardFaces'

/** 跳轉時放進瀏覽器歷史的狀態：從哪張卡片跳過來。History state of a jump. */
interface JumpState {
  jumpFrom?: number
}

/** 打開建卡畫面時放進瀏覽器歷史的狀態：上一筆就是原本的卡片。History state of the create form. */
interface CreateState {
  createOpened?: boolean
}

/** react-router 在瀏覽器歷史裡記的位置（`history.state.idx`）。The history index react-router keeps. */
const historyIndex = (): unknown => (window.history.state as { idx?: unknown } | null)?.idx

/**
 * 卡片瀏覽頁的導覽：狀態都在網址（見 `lib/cardBrowse.ts`），這裡提供讀取與各種改變的方式。
 * Navigation of the card browsing page; all state lives in the URL.
 *
 * - 選牌組、搜尋、換頁、從清單選卡：清空跳轉紀錄；搜尋、選卡也退出建卡畫面（`new`），選牌組不退出。
 * - 建卡畫面（`toggleCreate`、`closeCreate`）：打開時新增一筆歷史，上一頁就退出。建卡成功後表單留在
 *   原地；按成功提示上的「查看新卡片」才由 `showCreated` 切過去（新增一筆歷史，上一頁回到表單）。
 * - 卡面按鈕打開其他筆記（`openNotes`）：查出卡片後切換過去，記下目前這張並新增一筆瀏覽器歷史，
 *   所以「返回」與瀏覽器的上一頁都能回來。查詢期間網址若變了（使用者另選了卡片），結果作廢。
 * - 翻面：取代目前的歷史並保留跳轉狀態，翻面後「返回」仍能直接退回上一頁。
 * - 換卡（選卡、跳轉、返回）一律從正面開始；換卡前先把目前這筆歷史改成正面，之後用上一頁
 *   回到這張卡片時也是正面。
 * - `arrivedBack`：目前這個位置是不是往回到達的（「返回」或瀏覽器上一頁），換卡動畫據此倒著播。
 * - 記住位置：瀏覽位置（不含跳轉紀錄）存在 localStorage；從側邊欄回到這頁（網址沒有參數）時
 *   恢復上次的牌組、搜尋、頁碼與卡片。
 *
 * @returns 目前的狀態與改變它的函式。The state and the actions.
 */
export function useCardNavigation() {
  const [params, setParams] = useSearchParams()
  const state = parseBrowseParams(params)
  const { cardId, trail } = state
  const location = useLocation()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  // 非同步完成時要拿最新的網址比對；跳轉中不再接受新的跳轉；同一筆歷史只退一次
  const latestParams = useRef(params.toString())
  const jumping = useRef(false)
  const backFrom = useRef<string | null>(null)
  useEffect(() => {
    latestParams.current = params.toString()
  })

  // 記住瀏覽位置。進來時網址沒有參數就恢復上次的位置；恢復完成（網址變成記下的那一串）之前
  // 不覆寫記錄，否則第一次渲染的空網址會先把記錄清掉。只在這個分頁的位置改變時寫入、不跟著
  // 其他分頁同步——兩個分頁停在不同位置時才不會互相覆寫個沒完
  const pendingRestore = useRef<string | null>(null)
  if (pendingRestore.current === null) {
    pendingRestore.current = params.toString() === '' ? readRememberedSearch() : ''
  }
  useEffect(() => {
    if (pendingRestore.current) setParams(new URLSearchParams(pendingRestore.current), { replace: true })
    // 只在進入頁面時恢復一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const current = searchToRemember(params)
  useEffect(() => {
    if (pendingRestore.current) {
      if (current !== pendingRestore.current) return
      pendingRestore.current = ''
    }
    writeRememberedSearch(current)
  }, [current])

  /** 改網址參數；值為 null 或空字串時移除。Update URL params; null or '' removes one. */
  const update = (changes: Record<string, string | null>, options?: NavigateOptions) =>
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      for (const [key, value] of Object.entries(changes)) {
        if (value === null || value === '') next.delete(key)
        else next.set(key, value)
      }
      return next
    }, options)

  /**
   * 換到另一張卡片，從正面開始。目前在背面時，先把目前這筆歷史改成正面再新增一筆：之後按上一頁
   * 回到這張卡片也是正面。兩次導覽在同一個 tick，靠 React 18 的自動批次（含 await 之後的
   * openNotes）合併成一次重畫；若沒有合併，卡片面板會先看到同一張卡片翻回正面，多播一次翻面動畫。
   * Switches to another card on its front, first turning the current history
   * entry to the front; relies on React 18 batching both navigations.
   * @param changes - 要改的網址參數。The URL changes.
   * @param options - 這次導覽的選項；replace 時直接取代目前這筆（本來就會變成正面），不另外先改正面。
   *   Options of the navigation; with replace the current entry is replaced directly.
   */
  const switchCard = (changes: Record<string, string | null>, options?: NavigateOptions) => {
    if (state.side === 'answer' && !options?.replace) {
      const front = new URLSearchParams(params)
      front.delete('side')
      setParams(front, { replace: true, state: location.state })
    }
    update({ ...changes, side: null }, options)
  }

  /**
   * 查出這些筆記要顯示的卡片（第一則筆記 ord 最小的那張），交給 `onFound`；查不到或查詢失敗時以 toast
   * 說明。`openNotes` 與 `showCreated` 共用：跳轉中不再接受新的；查詢期間網址若變了（使用者另選了
   * 卡片），結果作廢。
   * Finds the card to show for these notes and hands it to `onFound`; shared by
   * openNotes and showCreated.
   * @param noteIds - 筆記 ID。The note IDs.
   * @param messages - 查不到、查詢失敗時的 toast。The toasts for not found and failure.
   * @param onFound - 找到卡片時。Called with the card ID.
   * @param staleTime - 查詢結果可沿用多久（毫秒）。How long a cached lookup stays fresh.
   */
  const findNoteCard = async (
    noteIds: number[],
    messages: { notFound: { title: string; description: string }; failed: { title: string; hint?: string } },
    onFound: (target: number) => void,
    staleTime = 0,
  ) => {
    if (noteIds.length === 0 || jumping.current) return
    jumping.current = true
    const startedAt = latestParams.current
    try {
      const result = await queryClient.fetchQuery({
        queryKey: ['note-cards', noteIds.join(',')],
        queryFn: () => FluencyTidesAPI.browseCards({ q: `nid:${noteIds.join(',')}`, pageSize: BROWSE_PAGE_SIZE }),
        staleTime,
        retry: retryTransient,
      })
      if (latestParams.current !== startedAt) return
      const target = pickNoteCard(result.cards, noteIds)
      if (target === null) toast.error(messages.notFound.title, { description: messages.notFound.description })
      else onFound(target)
    } catch (error) {
      if (latestParams.current === startedAt) {
        const message = describeApiError(error).message
        toast.error(messages.failed.title, {
          description: messages.failed.hint ? `${message}。${messages.failed.hint}` : message,
        })
      }
    } finally {
      jumping.current = false
    }
  }

  /**
   * 卡面要打開這些筆記：找出它們的卡片，切換過去並記下目前這張。
   * Opens the notes a card face asks for, remembering the current card.
   */
  const openNotes = async (noteIds: number[]) => {
    if (cardId === null) return
    await findNoteCard(
      noteIds,
      {
        notFound: { title: '找不到這張筆記', description: `筆記 ${noteIds.join('、')} 不存在，可能已被刪除。` },
        failed: { title: '無法打開這張筆記' },
      },
      (target) => {
        if (target === cardId) return
        const jump: JumpState = { jumpFrom: cardId }
        switchCard({ card: String(target), trail: pushTrail(trail, cardId) }, { state: jump })
      },
      30_000,
    )
  }

  /**
   * 打開建卡表單（右欄）：新增一筆瀏覽器歷史，上一頁就回到原本的卡片；`card`、`trail` 保留。
   * 不帶跳轉狀態（`jumpFrom`）：這筆歷史的上一筆是同一張卡片，帶過來的話「返回」會誤以為上一筆
   * 就是跳轉前的卡片。
   * Opens the create form in a new history entry, keeping the current card but
   * not the jump state (the previous entry is the same card).
   */
  const openCreate = () => {
    if (state.creating) return
    const opened: CreateState = { createOpened: true }
    update({ new: '1' }, { state: opened })
  }

  /**
   * 關閉建卡表單，回到原本看的卡片：由 `openCreate` 打開的直接退回上一筆歷史（就是原本的卡片），
   * 否則（重新整理、從連結或草稿通知的「前往」打開）移除 `new`、取代目前這筆。
   * Closes the create form, going back when `openCreate` opened it.
   */
  const closeCreate = () => {
    if (!state.creating) return
    if ((location.state as CreateState | null)?.createOpened) navigate(-1)
    else update({ new: null }, { replace: true })
  }

  /** 清單標題的「＋」：打開或關閉建卡表單。Toggles the create form. */
  const toggleCreate = () => (state.creating ? closeCreate() : openCreate())

  /**
   * 打開剛建立的筆記的卡片（建卡畫面成功提示上的「查看新卡片」）：退出建卡畫面並新增一筆瀏覽器歷史，
   * 上一頁回到建卡畫面。多張筆記時打開第一則筆記 ord 最小的那張。查詢期間網址若變了，結果作廢。
   * Opens the card of a just-created note from the create screen, in a new
   * history entry so going back returns to the form.
   * @param noteIds - 建立的筆記 ID。The created note IDs.
   * @param fullView - 打開手機的全螢幕看卡畫面。Whether to open the phone's full-screen view.
   */
  const showCreated = async (noteIds: number[], fullView = false) => {
    const search = `nid:${noteIds.join(',')}`
    await findNoteCard(
      noteIds,
      {
        notFound: { title: '找不到新卡片', description: `可在清單搜尋 ${search} 確認。` },
        failed: { title: '無法打開新卡片', hint: `可在清單搜尋 ${search} 找到它。` },
      },
      // fullView：手機上打開全螢幕看卡畫面（清單下方沒有卡面）
      (target) =>
        switchCard({ new: null, card: String(target), trail: null, [CARD_VIEW_PARAM]: fullView ? CARD_VIEW_FULL : null }),
    )
  }

  /**
   * 回到跳轉前的卡片：上一筆瀏覽器歷史就是跳轉前的狀態時直接返回（前進也能用），否則（例如
   * 重新整理或從連結打開）改網址。
   * Goes back to the card before the last jump.
   */
  const goBack = () => {
    const previous = trail[trail.length - 1]
    if (previous === undefined || backFrom.current === location.key) return
    backFrom.current = location.key
    if ((location.state as JumpState | null)?.jumpFrom === previous) {
      navigate(-1)
    } else {
      const back: BackState = { back: true }
      switchCard({ card: String(previous), trail: trail.slice(0, -1).join(',') }, { replace: true, state: back })
    }
  }

  // 目前這個位置是不是往回到達的：每到一個新位置（location.key）時判斷一次，在 render 中對齊
  const navigationType = useNavigationType()
  const [arrival, setArrival] = useState(() => ({ key: location.key, index: historyIndex(), back: false }))
  if (arrival.key !== location.key) {
    const index = historyIndex()
    setArrival({ key: location.key, index, back: isBackNavigation(navigationType, location.state, index, arrival.index) })
  }

  return {
    ...state,
    arrivedBack: arrival.key === location.key && arrival.back,
    // 搜尋、從清單選卡代表要看卡片：一併退出建卡畫面（換頁、翻面不退出）。選牌組不退出：建卡畫面開著時
    // 換牌組是要改建在哪裡，填到一半的表單保持開著（`docs/wip/retire_generate_page_FEAT_2026-11-23.md` D4）
    selectDeck: (deck: string | null) =>
      update({ deck, page: null, card: null, trail: null, new: state.creating ? '1' : null, [CARD_VIEW_PARAM]: null }),
    submitSearch: (q: string) =>
      update({ q, page: null, card: null, trail: null, new: null, [CARD_VIEW_PARAM]: null }),
    setPage: (page: number) => update({ page: page > 1 ? String(page) : null }),
    // 點目前這張卡片不算換卡，保留正反面
    // fullView：網址多帶 view=card，Cards 頁據此蓋上全螢幕看卡畫面；返回上一筆（沒有 view）就回到清單
    // view 的規則：選牌組、搜尋、從清單選卡（電腦）、清掉卡片都會拿掉它（離開看卡畫面）；卡面上的跳轉
    // （openNotes、goBack）保留它，在看卡畫面裡一步步跳、返回時也一步步退回（D7）；showCreated 由呼叫端決定
    selectCard: (id: number, fullView = false) => {
      const changes = { card: String(id), trail: null, new: null, [CARD_VIEW_PARAM]: fullView ? CARD_VIEW_FULL : null }
      return id === cardId ? update(changes) : switchCard(changes)
    },
    clearCard: () => update({ card: null, trail: null, [CARD_VIEW_PARAM]: null }),
    setSide: (side: CardSide) =>
      update({ side: side === 'answer' ? side : null }, { replace: true, state: location.state }),
    openNotes,
    goBack,
    toggleCreate,
    closeCreate,
    showCreated,
  }
}
