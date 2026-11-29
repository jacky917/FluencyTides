import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { CircleAlert } from 'lucide-react'
import { TINT_EXPANDED } from '../../lib/interactionStyles'
import { popoverOffset, popoverPlacement, type PopoverPlacement } from '../../lib/popover'
import { cn } from '../../lib/utils'

/** 驚嘆號的顏色：跟著它說明的狀態。The icon colour, following the state it explains. */
export type InfoPopoverTone = 'muted' | 'warn' | 'error'

const TONE_CLASSES: Record<InfoPopoverTone, string> = {
  muted: 'text-muted-foreground',
  warn: 'text-warning-foreground',
  error: 'text-destructive',
}

/**
 * 「!」按鈕加上浮出的說明框：把太長的說明（錯誤訊息、處理建議）收起來，點了才在按鈕下方浮出，
 * 不改變這一行的高度；再點一次、點旁邊或按 Esc 就關掉。說明框不會超出視窗左右；下方放不下時改到上方；
 * 開著時視窗大小改變（例如手機轉向）會重新定位。
 * A "!" button with a floating explanation: long text stays hidden until clicked, floats below the button
 * (above when there is no room below) without changing the line's height, stays inside the viewport,
 * follows window resizes, and closes on a second click, an outside click, or Escape.
 * @param props.label - 按鈕的名稱（給螢幕閱讀器與滑過提示），例如「AnkiWeb 同步的說明」。The button's name.
 * @param props.tone - 驚嘆號的顏色。The icon colour.
 * @param props.children - 說明內容。The explanation.
 * @param props.className - 外框額外的 class。Extra classes for the wrapper.
 * @returns 按鈕與說明框 JSX。The button and bubble JSX.
 */
export function InfoPopover({
  label,
  tone = 'muted',
  children,
  className,
}: {
  label: string
  tone?: InfoPopoverTone
  children: ReactNode
  className?: string
}) {
  const [open, setOpen] = useState(false)
  const [offset, setOffset] = useState(0)
  const [placement, setPlacement] = useState<PopoverPlacement>('below')
  const wrapperRef = useRef<HTMLSpanElement>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const bubbleRef = useRef<HTMLSpanElement>(null)
  const id = useId()

  // 打開時在繪製前量好位置，說明框超出視窗右邊就往左移，不會先閃到錯的地方。寬度用版面的寬度
  // （clientWidth），不用 innerWidth：手機上內容一超出，瀏覽器縮小畫面，innerWidth 會跟著變大。
  // Measured before paint against the layout width (clientWidth): on phones innerWidth grows when the
  // content overflows and the browser zooms out.
  const reposition = useCallback(() => {
    if (!buttonRef.current || !bubbleRef.current) return
    const anchor = buttonRef.current.getBoundingClientRect()
    const viewport = document.documentElement
    // 6px 是說明框和按鈕之間的間距（mt-1.5／mb-1.5）。The 6px gap between the button and the bubble.
    const height = bubbleRef.current.offsetHeight + 6
    setOffset(popoverOffset(anchor.left, bubbleRef.current.offsetWidth, viewport.clientWidth))
    setPlacement(popoverPlacement(anchor.top, anchor.bottom, height, viewport.clientHeight))
  }, [])

  useLayoutEffect(() => {
    if (open) reposition()
  }, [open, reposition])

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (!wrapperRef.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      setOpen(false)
      buttonRef.current?.focus()
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    window.addEventListener('resize', reposition)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
      window.removeEventListener('resize', reposition)
    }
  }, [open, reposition])

  return (
    <span ref={wrapperRef} className={cn('relative inline-flex shrink-0 align-middle', className)}>
      <button
        ref={buttonRef}
        type="button"
        aria-label={label}
        title={label}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => setOpen((value) => !value)}
        className={cn(
          'inline-flex h-5 w-5 items-center justify-center rounded-full transition-colors',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring',
          TONE_CLASSES[tone],
          TINT_EXPANDED,
        )}
      >
        <CircleAlert className="h-4 w-4" aria-hidden />
      </button>
      {open && (
        <span
          ref={bubbleRef}
          id={id}
          role="dialog"
          aria-label={label}
          style={{ left: offset }}
          className={cn(
            'absolute z-30 w-max max-w-[min(20rem,calc(100vw-2rem))]',
            placement === 'below' ? 'top-full mt-1.5' : 'bottom-full mb-1.5',
            'whitespace-normal break-words rounded-md border bg-popover px-3 py-2 text-left text-xs font-normal',
            'leading-relaxed text-popover-foreground shadow-md',
          )}
        >
          {children}
        </span>
      )}
    </span>
  )
}
