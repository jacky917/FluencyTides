import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react'
import { Loader2 } from 'lucide-react'
import { useNoteAction } from '../hooks/useNoteAction'
import { dropPosition, movePreview, moveItemParams, rowKeys, rowShift, segmentGroups } from '../lib/listReorder'
import type { JsonFieldSpec, JsonFieldState } from '../types/api'
import { Button } from './ui/button'

/** {@link ListReorder} 的 props。Props of {@link ListReorder}. */
interface ListReorderProps {
  handlerName: string
  noteId: number
  field: string
  spec: JsonFieldSpec
  state: JsonFieldState
  /** 正在排的那一段。The segment being reordered. */
  segment: string
  /** 改排另一段。Switches to another segment. */
  onSegmentChange: (segment: string) => void
  /** 按「完成」。Leaves reorder mode. */
  onDone: () => void
  /** 一筆的摘要。An item's summary. */
  label: (index: number) => string
  /** 長按或選單進來的那一筆的指紋（標出來；移動後序號會變，所以用指紋）。The item reorder mode was entered from. */
  focusFingerprint?: string | null
  /**
   * 編輯視窗別處有未儲存的修改時的說明：每移一次都會換掉整張筆記、蓋掉那些修改，所以這時把手停用。
   * Why moving is blocked right now; the handles are disabled while it is set.
   */
  blockedReason?: string | null
}

/** 拖動中的狀態（位置都相對於清單本身，捲動時也對得上）。The drag in progress. */
interface Drag {
  pointerId: number
  /** 拖的是段內第幾列。The dragged row's position. */
  from: number
  /**
   * 拖的那一筆在原始清單的序號與指紋（按下時記住：拖動中清單重新讀取時，放開才查會送出換到那個位置的另一筆）。
   * The dragged item, fixed when the press began.
   */
  index: number
  fingerprint: string
  /** 放開會落在段內第幾列。Where it would land. */
  over: number
  /** 開始拖時指標的 y。The pointer's y when the drag began. */
  startY: number
  /** 指標移動了多少。How far the pointer moved. */
  dy: number
  /** 開始拖時每一列的上緣。Each row's top when the drag began. */
  tops: number[]
  /** 開始拖時每一列的高度。Each row's height when the drag began. */
  heights: number[]
  /** 開始拖時每一列的中心（算放下的位置用）。Each row's center when the drag began. */
  centers: number[]
  /** 拖的那一列的高度（虛線框也是這個高）。The dragged row's height. */
  height: number
}

/** 列與列的間距：要和下面 `ol` 的 `space-y-1` 一致。The gap between rows. */
const ROW_GAP = 4

/**
 * 虛線框的位置：放下的那一列原本的位置（往下拖時對齊那一列的下緣，列高不同時也貼著）。
 * Where the dashed placeholder goes.
 */
function placeholderTop(drag: Drag): number {
  if (drag.over <= drag.from) return drag.tops[drag.over]
  return drag.tops[drag.over] + drag.heights[drag.over] - drag.height
}

/** 靠近捲動區上下緣多少像素時自動捲動。The edge zone that scrolls while dragging. */
const AUTO_SCROLL_EDGE = 48
/** 在邊緣時每次指標移動捲幾像素（停著不動就不捲）。Pixels scrolled per pointer move at the edge. */
const AUTO_SCROLL_STEP = 12

/** 往上找會捲動的祖先（編輯視窗的內容區）。The nearest scrollable ancestor. */
function scrollParent(element: HTMLElement | null): HTMLElement | null {
  for (let node = element?.parentElement ?? null; node; node = node.parentElement) {
    const { overflowY } = getComputedStyle(node)
    if ((overflowY === 'auto' || overflowY === 'scroll') && node.scrollHeight > node.clientHeight) return node
  }
  return null
}

/**
 * 清單的排序模式（person_list_reorder 計畫書 D7，C 方案）：正在排的那一段每一筆左邊有把手 ⠿，拖動的那一筆跟著手指走，
 * 放下的位置顯示虛線空框（`tint` 色），其他列用位移讓出位置；其他段變淡、不能拖進來。每次放開就呼叫 `move_item`（D4）：
 * 畫面先換成新順序，失敗時恢復並顯示原因。
 * 把手是按鈕，聚焦時上、下方向鍵一次移一格。觸控與滑鼠都用 Pointer Events。
 * Reorder mode of a list: drag handles, a dashed placeholder, one `move_item` per drop.
 * @returns 區塊 JSX。Section JSX.
 */
export function ListReorder({
  handlerName,
  noteId,
  field,
  spec,
  state,
  segment,
  onSegmentChange,
  onDone,
  label,
  focusFingerprint = null,
  blockedReason = null,
}: ListReorderProps) {
  const run = useNoteAction()
  const { groups, others } = segmentGroups(spec, state)
  const active = groups.find((group) => group.name === segment)?.indices ?? []
  // 送出期間先顯示新的順序（原始清單的序號）；成功時換成回應的筆記，失敗時拿掉＝恢復原順序
  const [pending, setPending] = useState<number[] | null>(null)
  const [drag, setDrag] = useState<Drag | null>(null)
  const dragRef = useRef<Drag | null>(null)
  const listRef = useRef<HTMLOListElement>(null)
  const sectionRef = useRef<HTMLElement>(null)
  const rowRefs = useRef(new Map<number, HTMLLIElement>())
  const handleRefs = useRef(new Map<string, HTMLButtonElement>())
  // 用鍵盤移動之後，把焦點放回移動的那一筆的把手（以 rowKeys 的鍵找，序號會變）
  const [refocus, setRefocus] = useState<string | null>(null)

  const order = pending ?? active
  const busy = run.isPending
  // 不能移的時候（送出中、別處有未儲存的修改）：把手停用，也不接受拖動與方向鍵
  const locked = busy || blockedReason !== null
  const keys = rowKeys(state.fingerprints)

  // 進來時那一欄從表單縮成摘要，原本看的位置會跑掉：捲到排序模式的開頭
  useEffect(() => {
    sectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [])

  useEffect(() => {
    if (refocus === null) return
    const handle = handleRefs.current.get(refocus)
    if (handle?.isConnected) handle.focus()
    // 送出期間把手停用、會失去焦點：寫完（不論成敗）再放回去一次
    if (!busy) setRefocus(null)
  }, [refocus, busy, state.version])

  const updateDrag = (next: Drag | null) => {
    dragRef.current = next
    setDrag(next)
  }

  /**
   * 把段內第 `from` 列（原始序號 `index`、指紋 `fingerprint`）移到第 `to` 列。身分由呼叫端在動作開始時取好：
   * 清單在拖動中重新讀取時，後端會因指紋對不上回 409，不會移到另一筆。
   */
  const commit = (from: number, to: number, index: number, fingerprint: string, viaKeyboard = false) => {
    if (from === to || locked) return
    setPending(movePreview(order, from, to))
    if (viaKeyboard) setRefocus(keys[index])
    run.mutate(
      { handlerName, noteId, action: 'move_item', params: moveItemParams(field, index, fingerprint, segment, to),
        label: '調整順序', success: `已移到「${segment}」的第 ${to + 1} 筆` },
      { onSettled: () => setPending(null) },
    )
  }

  /** 段內第 `position` 列的原始序號與指紋；對不上時（不該發生）記下來並回 null。The row's identity. */
  const identityAt = (position: number): { index: number; fingerprint: string } | null => {
    const index = order[position]
    const fingerprint = index === undefined ? undefined : state.fingerprints[index]
    if (index === undefined || fingerprint === undefined) {
      console.error('[ListReorder] 排序位置對不上清單', { position, order, count: state.fingerprints.length })
      return null
    }
    return { index, fingerprint }
  }

  const onPointerDown = (event: ReactPointerEvent<HTMLButtonElement>, position: number) => {
    if (locked || order.length < 2 || (event.pointerType === 'mouse' && event.button !== 0)) return
    const list = listRef.current
    if (!list) return
    const identity = identityAt(position)
    if (!identity) return
    const listTop = list.getBoundingClientRect().top
    const rects = order.map((index) => rowRefs.current.get(index)?.getBoundingClientRect())
    if (rects.some((rect) => rect === undefined)) {
      console.error('[ListReorder] 找不到某一列的元素，無法開始拖動', { order })
      return
    }
    event.preventDefault()
    try {
      // 觸控時讓之後的事件都給把手（手指移出把手也追得到）
      event.currentTarget.setPointerCapture(event.pointerId)
    } catch {
      // 拿不到 capture（例如指標已經放開）也照樣開始：移動與放開由 window 上的監聽處理
    }
    const tops = rects.map((rect) => rect!.top - listTop)
    updateDrag({
      pointerId: event.pointerId,
      from: position,
      ...identity,
      over: position,
      startY: event.clientY - listTop,
      dy: 0,
      tops,
      heights: rects.map((rect) => rect!.height),
      centers: rects.map((rect, i) => tops[i] + rect!.height / 2),
      height: rects[position]!.height,
    })
  }

  // 拖動中的移動、放開、取消掛在 window 上：把手有 pointer capture 時事件照樣會傳到 window；沒拿到 capture（或滑鼠移出
  // 把手）也不會卡在拖動中。處理器透過 ref 讀最新的 commit
  const commitRef = useRef(commit)
  commitRef.current = commit
  const dragging = drag !== null
  useEffect(() => {
    if (!dragging) return
    const onMove = (event: PointerEvent) => {
      const current = dragRef.current
      const list = listRef.current
      if (!current || !list || event.pointerId !== current.pointerId) return
      const dy = event.clientY - list.getBoundingClientRect().top - current.startY
      const over = dropPosition(current.centers, current.from, current.centers[current.from] + dy)
      updateDrag({ ...current, dy, over })
      // 拖到捲動區的上下緣時自動捲動（位置相對於清單，捲動後照樣對得上）
      const scroller = scrollParent(list)
      if (scroller) {
        const box = scroller.getBoundingClientRect()
        if (event.clientY < box.top + AUTO_SCROLL_EDGE) scroller.scrollBy(0, -AUTO_SCROLL_STEP)
        else if (event.clientY > box.bottom - AUTO_SCROLL_EDGE) scroller.scrollBy(0, AUTO_SCROLL_STEP)
      }
    }
    const onUp = (event: PointerEvent) => {
      const current = dragRef.current
      if (!current || event.pointerId !== current.pointerId) return
      updateDrag(null)
      commitRef.current(current.from, current.over, current.index, current.fingerprint)
    }
    const onCancel = (event: PointerEvent) => {
      if (dragRef.current?.pointerId === event.pointerId) updateDrag(null)
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onCancel)
    return () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onCancel)
    }
  }, [dragging])

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, position: number) => {
    let to: number
    if (event.key === 'ArrowUp') to = position - 1
    else if (event.key === 'ArrowDown') to = position + 1
    else return
    if (to < 0 || to >= order.length) return
    event.preventDefault()
    const identity = identityAt(position)
    if (identity) commit(position, to, identity.index, identity.fingerprint, true)
  }

  return (
    <section
      ref={sectionRef}
      className="scroll-mt-2 space-y-3 rounded-md border border-tint-border p-3"
      aria-label={`${spec.title}：調整順序`}
      data-testid="list-reorder"
    >
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-semibold">{spec.title}・調整順序</h3>
        {busy && <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" aria-label="儲存中" />}
        <Button size="sm" className="ml-auto h-7 px-3" onClick={onDone} disabled={drag !== null}>
          完成
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        拖動 ⠿ 調整「{segment}」的順序，放開就儲存（也可以聚焦把手後按上、下方向鍵）。
      </p>
      {blockedReason && (
        <p role="status" className="rounded-md border border-amber-500/50 bg-amber-500/10 px-2 py-1 text-xs text-amber-900 dark:text-amber-200">
          {blockedReason}，才能繼續調整順序（每移一次都會重新讀取這張卡片，未儲存的修改會被蓋掉）。
        </p>
      )}

      {groups.map((group) =>
        group.name === segment ? (
          <div key={group.name} className="space-y-1">
            <SegmentHeading name={group.name} count={group.indices.length} />
            {order.length === 0 ? (
              <p className="text-xs text-muted-foreground">這一段沒有資料。</p>
            ) : (
              <ol ref={listRef} className="relative space-y-1">
                {/* 每一列一直掛在原處（拖的那一列拿掉的話，把手會失去 pointer capture、收不到放開）：拖動時用位移
                    讓出放下的位置，虛線框畫在那個位置上 */}
                {drag && (
                  <li
                    aria-hidden="true"
                    className="pointer-events-none absolute inset-x-0 rounded-md border-2 border-dashed border-tint-border bg-tint"
                    style={{ top: placeholderTop(drag), height: drag.height }}
                  />
                )}
                {order.map((slot, position) => {
                  const isDragged = drag?.from === position
                  const shift = drag && !isDragged ? rowShift(position, drag.from, drag.over, drag.height + ROW_GAP) : 0
                  const isFocused = focusFingerprint !== null && state.fingerprints[slot] === focusFingerprint && pending === null
                  const rowState = isDragged
                    ? 'z-10 border-tint-border shadow-lg'
                    : `${drag ? 'transition-transform duration-150' : ''} ${isFocused ? 'ring-2 ring-primary' : ''}`
                  return (
                    <li
                      key={keys[slot]}
                      ref={(node) => {
                        if (node) rowRefs.current.set(slot, node)
                        else rowRefs.current.delete(slot)
                      }}
                      className={`relative flex items-center gap-2 rounded-md border bg-background px-2 py-1.5 text-sm ${rowState}`}
                      style={drag ? { transform: `translateY(${isDragged ? drag.dy : shift}px)` } : undefined}
                    >
                      <DragHandle
                        label={label(slot)}
                        disabled={locked || order.length < 2}
                        buttonRef={(node) => {
                          if (node) handleRefs.current.set(keys[slot], node)
                          else handleRefs.current.delete(keys[slot])
                        }}
                        onPointerDown={(event) => onPointerDown(event, position)}
                        onKeyDown={(event) => onKeyDown(event, position)}
                      />
                      <span className="min-w-0 flex-1 truncate">{label(slot)}</span>
                    </li>
                  )
                })}
              </ol>
            )}
          </div>
        ) : (
          <div key={group.name} className="space-y-1" aria-disabled="true">
            <div className="flex items-center gap-2">
              <SegmentHeading name={group.name} count={group.indices.length} />
              {group.indices.length > 0 && <span className="text-xs text-muted-foreground">不能拖進來</span>}
              {group.indices.length >= 2 && (
                <Button
                  size="sm"
                  variant="outline"
                  className="ml-auto h-6 px-2 text-xs"
                  disabled={busy || drag !== null}
                  onClick={() => onSegmentChange(group.name)}
                >
                  排這一段
                </Button>
              )}
            </div>
            <ul className="space-y-1 opacity-50">
              {group.indices.map((index) => (
                <li key={index} className="flex items-center gap-2 rounded-md border border-dashed px-2 py-1.5 text-sm">
                  <span className="w-7 shrink-0" aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate">{label(index)}</span>
                </li>
              ))}
            </ul>
          </div>
        ),
      )}

      {others.length > 0 && (
        <div className="space-y-1">
          <SegmentHeading name="格式不對（不能排序）" count={others.length} />
          <ul className="space-y-1 opacity-50">
            {others.map((index) => (
              <li key={index} className="rounded-md border border-dashed px-2 py-1.5 text-sm">
                <span className="truncate">{label(index) || '（格式不對）'}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  )
}

/** 段名與筆數。A segment's name and count. */
function SegmentHeading({ name, count }: { name: string; count: number }) {
  return (
    <p className="text-xs font-medium text-muted-foreground">
      {name}・{count} 筆
    </p>
  )
}

/** 拖動的把手 ⠿（`touch-action: none`：拖的時候頁面不捲動）。The drag handle. */
function DragHandle({
  label,
  disabled,
  buttonRef,
  ...handlers
}: {
  label: string
  disabled: boolean
  buttonRef: (node: HTMLButtonElement | null) => void
  onPointerDown: (event: ReactPointerEvent<HTMLButtonElement>) => void
  onKeyDown: (event: KeyboardEvent<HTMLButtonElement>) => void
}) {
  return (
    <button
      ref={buttonRef}
      type="button"
      aria-label={`拖動調整順序：${label}`}
      disabled={disabled}
      className="flex h-7 w-7 shrink-0 cursor-grab touch-none select-none items-center justify-center rounded text-base text-muted-foreground hover:bg-tint hover:text-tint-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring active:cursor-grabbing disabled:cursor-not-allowed disabled:opacity-40"
      {...handlers}
    >
      ⠿
    </button>
  )
}
