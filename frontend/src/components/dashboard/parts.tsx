/**
 * 儀表板各區塊共用的小元件：區塊外框、數字磚、狀態列、區塊讀不到時的說明。
 * Shared pieces of the dashboard sections.
 */

import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { AlertTriangle, CheckCircle2, CircleDashed, XCircle } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '../ui/card'
import { Button } from '../ui/button'
import { Skeleton } from '../ui/skeleton'
import { InfoPopover, type InfoPopoverTone } from '../shared/InfoPopover'
import { TINT_HOVER } from '../../lib/interactionStyles'
import { cn } from '../../lib/utils'
import type { DashboardSectionError } from '../../types/api'

/**
 * 儀表板的一個區塊。
 * One dashboard section.
 * @param props.title - 標題。The title.
 * @param props.description - 標題下的說明。The description.
 * @param props.className - 額外的 class（例如跨兩欄）。Extra classes.
 * @param props.children - 內容。The content.
 * @returns 區塊 JSX。Section JSX.
 */
export function SectionCard({
  title,
  description,
  className,
  children,
}: {
  title: string
  description?: ReactNode
  className?: string
  children: ReactNode
}) {
  return (
    <Card className={cn('min-w-0', className)}>
      <CardHeader className="pb-3">
        <CardTitle className="text-lg">{title}</CardTitle>
        {description && <CardDescription>{description}</CardDescription>}
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  )
}

/**
 * 區塊讀取中的骨架：固定高度，資料回來時版面不跳。
 * A fixed-height skeleton so the layout does not jump.
 * @param props.height - 骨架高度的 class。The height class.
 * @returns 骨架 JSX。Skeleton JSX.
 */
export function SectionSkeleton({ height }: { height: string }) {
  return <Skeleton className={cn('w-full', height)} />
}

/** 各錯誤代碼的簡短說明；完整訊息收在「!」裡。Short texts per error code; the message is behind "!". */
const SECTION_ERROR_TEXTS: Record<DashboardSectionError['code'], string> = {
  ANKI_UNREACHABLE: '無法讀取 Anki',
  ANKI_ERROR: 'Anki 回報錯誤',
  TIMEOUT: '讀取逾時',
  INTERNAL: '發生未預期的錯誤',
}

/**
 * 區塊讀不到時的簡短原因與重試；完整的錯誤訊息收在「!」的說明框裡。
 * Why a section could not be read, briefly, with a retry button; the full message is behind "!".
 * @param props.error - 錯誤。The error.
 * @param props.onRetry - 重試：重新讀取整個儀表板（不同步 AnkiWeb）。Reloads the dashboard without syncing.
 * @param props.retrying - 是否正在重試。Whether a retry is running.
 * @returns 說明 JSX。Notice JSX.
 */
export function SectionErrorNotice({
  error,
  onRetry,
  retrying,
}: {
  error: DashboardSectionError
  onRetry: () => void
  retrying: boolean
}) {
  return (
    <div role="alert" className="flex flex-col items-start gap-3 rounded-lg border border-destructive/40 p-4 text-sm">
      <div className="flex items-center gap-2 text-destructive">
        <XCircle className="h-4 w-4 shrink-0" aria-hidden />
        <span>{SECTION_ERROR_TEXTS[error.code] ?? '無法讀取這個區塊'}</span>
        <InfoPopover label="錯誤的詳細說明" tone="error">
          {error.message}
        </InfoPopover>
      </div>
      <Button variant="outline" size="sm" onClick={onRetry} disabled={retrying}>
        重試
      </Button>
    </div>
  )
}

/**
 * 一個數字磚；有 `to` 時整塊是連結（滑過時淡藍）。
 * A number tile; a link when `to` is given.
 * @param props.label - 數字的名稱。The label.
 * @param props.value - 數字。The number.
 * @param props.unit - 接在數字右邊的單位，例如「次」。The unit after the number.
 * @param props.to - 點下去的網址。Where it links to.
 * @param props.title - 滑過時的完整說明。The tooltip.
 * @returns 數字磚 JSX。Tile JSX.
 */
export function StatTile({
  label,
  value,
  unit,
  to,
  title,
}: {
  label: string
  value: number | string
  unit?: string
  to?: string
  title?: string
}) {
  const body = (
    <>
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1 flex items-baseline gap-1">
        <span className="text-2xl font-semibold tabular-nums">
          {typeof value === 'number' ? value.toLocaleString('zh-TW') : value}
        </span>
        {unit && <span className="text-xs text-muted-foreground">{unit}</span>}
      </div>
    </>
  )
  const base = 'block min-w-0 rounded-lg border p-3'
  if (!to) {
    return (
      <div className={base} title={title}>
        {body}
      </div>
    )
  }
  return (
    <Link
      to={to}
      title={title}
      className={cn(
        base,
        'transition-colors hover:border-tint-border focus-visible:border-focus focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring',
        TINT_HOVER,
      )}
    >
      {body}
    </Link>
  )
}

/** 狀態列的四種狀態。The four states of a status line. */
export type StatusTone = 'ok' | 'warn' | 'error' | 'idle'

/** 「!」的顏色跟著這一列的狀態。The "!" colour follows the line's state. */
const EXPLAIN_TONES: Record<StatusTone, InfoPopoverTone> = { ok: 'muted', warn: 'warn', error: 'error', idle: 'muted' }

const TONE_ICONS: Record<StatusTone, { icon: typeof CheckCircle2; className: string; label: string }> = {
  ok: { icon: CheckCircle2, className: 'text-success-foreground', label: '正常' },
  warn: { icon: AlertTriangle, className: 'text-warning-foreground', label: '注意' },
  error: { icon: XCircle, className: 'text-destructive', label: '異常' },
  idle: { icon: CircleDashed, className: 'text-muted-foreground', label: '沒有資料' },
}

/**
 * 系統狀態的一列：圖示加文字（不只靠顏色），右邊是細節。
 * One status line: an icon and words, never colour alone, with details on the right.
 * @param props.name - 項目名稱。The item.
 * @param props.tone - 狀態。The state.
 * @param props.status - 狀態文字，例如「已連線」。The status text.
 * @param props.detail - 細節，例如版本或錯誤訊息。Details.
 * @param props.to - 項目名稱的連結。Where the name links to.
 * @param props.title - 滑過狀態時的說明。The tooltip of the status.
 * @param props.explain - 太長、收在「!」裡的說明（錯誤訊息、處理建議）。The long explanation behind "!".
 * @returns 狀態列 JSX。Status line JSX.
 */
export function StatusLine({
  name,
  tone,
  status,
  detail,
  to,
  title,
  explain,
}: {
  name: string
  tone: StatusTone
  status: string
  detail?: ReactNode
  to?: string
  title?: string
  explain?: ReactNode
}) {
  const { icon: Icon, className, label } = TONE_ICONS[tone]
  return (
    // 名稱一欄固定寬，狀態與細節在右欄換行，窄螢幕也不會跑到名稱底下。
    // A fixed name column; the status and details wrap inside the right column.
    <li className="grid grid-cols-[7rem_minmax(0,1fr)] gap-x-3 py-2 text-sm">
      <span className="text-muted-foreground">
        {to ? (
          <Link to={to} className="underline-offset-4 hover:text-foreground hover:underline">
            {name}
          </Link>
        ) : (
          name
        )}
      </span>
      <span className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
        {/* 文字用一般文字色，狀態色只給圖示（不只靠顏色）。Status colour on the icon only. */}
        <span className="flex items-center gap-1.5 font-medium" title={title}>
          <Icon className={cn('h-4 w-4 shrink-0 self-center', className)} aria-label={label} />
          {status}
          {explain ? (
            <InfoPopover label={`${name}的說明`} tone={EXPLAIN_TONES[tone]}>
              {explain}
            </InfoPopover>
          ) : null}
        </span>
        {detail && <span className="min-w-0 break-words text-muted-foreground">{detail}</span>}
      </span>
    </li>
  )
}
