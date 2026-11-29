import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import { toast } from 'sonner'
import { FluencyTidesAPI } from '../api/client'
import { Button } from '../components/ui/button'
import { InfoPopover } from '../components/shared/InfoPopover'
import { CardBreakdownSection } from '../components/dashboard/CardBreakdownSection'
import { CardCountsSection } from '../components/dashboard/CardCountsSection'
import { PendingSection } from '../components/dashboard/PendingSection'
import { ReviewTrendSection } from '../components/dashboard/ReviewTrendSection'
import { SystemSection } from '../components/dashboard/SystemSection'
import { TodaySection } from '../components/dashboard/TodaySection'
import { describeApiError } from '../lib/apiError'
import { clockTime, headerStatus, issueText, type HeaderStatus, type HeaderTone } from '../lib/dashboard'
import { cn } from '../lib/utils'

/** 儀表板的 query key。The dashboard's query key. */
const DASHBOARD_KEY = ['dashboard'] as const
/** 和後端快取一樣長：這段時間內不重抓。Matches the backend cache. */
const STALE_MS = 60_000

/** 重新整理的階段：先同步 AnkiWeb，再重讀儀表板。The refresh phases: sync first, then reload. */
type RefreshPhase = 'idle' | 'syncing' | 'loading'

const PHASE_LABELS: Record<RefreshPhase, string> = { idle: '重新整理', syncing: '同步中…', loading: '讀取中…' }

// label 只在沒有問題清單時顯示（灰燈、綠燈）；黃燈、紅燈一定帶著問題，提示裡列的是問題。
// The label shows only without issues (grey, green); amber and red always carry their issues.
const TONE_STYLES: Record<HeaderTone, { light: string; text: string; label: string }> = {
  loading: { light: 'bg-muted-foreground/40 animate-pulse', text: '', label: '載入中' },
  ok: { light: 'bg-status-good', text: '', label: '全部正常' },
  warn: { light: 'bg-status-warning', text: 'text-warning-foreground', label: '部分服務異常' },
  error: { light: 'bg-destructive animate-pulse', text: 'text-destructive', label: '無法連線' },
}

/**
 * 頁首的狀態燈號與燈號右邊的一行原因（`docs/wip/dashboard_health_FEAT_2026-11-29.md` D4、D5）。
 * 原因不換行，放不下時截斷；滑過時列出所有問題與更新時間（窄螢幕有原因時「更新於」收在這裡）。有問題時旁邊
 * 多一個「!」，點了列出全部問題：手機上沒有滑過的提示。
 * The header light and the one-line reason next to it; it never wraps, and the tooltip lists every
 * issue plus the update time, which narrow screens do not show separately. With issues, a "!" lists them
 * all on click, since phones have no hover tooltips.
 * @param props.status - 燈號的判斷結果。The light's status.
 * @param props.updatedAt - 資料的時間（時:分），還沒有資料時為 null。The data's time, or null.
 * @returns 燈號 JSX。Light JSX.
 */
function StatusLight({ status, updatedAt }: { status: HeaderStatus; updatedAt: string | null }) {
  const style = TONE_STYLES[status.tone]
  const summary = status.issues.length > 0 ? status.issues.map(issueText).join('、') : style.label
  const title = updatedAt ? `${summary}（更新於 ${updatedAt}）` : summary
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <span role="status" title={title} className="flex min-w-0 items-center gap-1.5">
        <span className={cn('h-2.5 w-2.5 shrink-0 rounded-full', style.light)} aria-hidden />
        {status.text ? (
          <span className={cn('truncate whitespace-nowrap text-xs font-medium', style.text)}>{status.text}</span>
        ) : null}
        <span className="sr-only">{summary}</span>
      </span>
      {status.issues.length > 0 && (
        <InfoPopover label="所有問題" tone={status.tone === 'error' ? 'error' : 'warn'}>
          <ul className="space-y-1">
            {status.issues.map((issue) => (
              <li key={issue.text}>{issueText(issue)}</li>
            ))}
          </ul>
          {updatedAt && <p className="mt-1.5 text-muted-foreground">更新於 {updatedAt}</p>}
        </InfoPopover>
      )}
    </span>
  )
}

/**
 * 儀表板（總覽）：今日、複習趨勢、卡片數量、待處理、系統狀態
 * （`docs/archive/dashboard_stats_FEAT_2026-11-28.md`）。每個區塊各自顯示讀不到的原因，其他照常。
 * 「重新整理」先同步 AnkiWeb 再重讀（`docs/wip/dashboard_health_FEAT_2026-11-29.md` D1）；各區塊的「重試」
 * 只重讀，不同步。
 * The dashboard: each section shows its own failure; the refresh button syncs AnkiWeb, then reloads, while a
 * section's retry only reloads.
 * @returns 儀表板頁面 JSX。Dashboard page JSX.
 */
export default function Dashboard() {
  const queryClient = useQueryClient()
  const { data, isError, error, dataUpdatedAt, errorUpdatedAt } = useQuery({
    queryKey: DASHBOARD_KEY,
    queryFn: () => FluencyTidesAPI.getDashboard(),
    staleTime: STALE_MS,
    refetchOnWindowFocus: true,
    retry: 1,
  })
  const [phase, setPhase] = useState<RefreshPhase>('idle')
  // 這次按重新整理時同步請求本身失敗的原因；下一次同步請求成功時清掉。Cleared by the next successful request.
  const [syncRequestError, setSyncRequestError] = useState<string | null>(null)
  const refresh = useMutation({
    mutationFn: async ({ sync }: { sync: boolean }) => {
      if (sync) {
        setPhase('syncing')
        try {
          // 同步的結果（成功或失敗的原因）會出現在重讀之後的儀表板；這裡只處理同步請求本身失敗
          // （送不出去或後端回錯誤），它不會留在儀表板的資料裡，所以另外記著給燈號用。
          // The sync's outcome shows up in the reloaded dashboard; a failed request itself is kept for the light.
          await FluencyTidesAPI.syncDashboard()
          setSyncRequestError(null)
        } catch (err) {
          const message = describeApiError(err).message
          setSyncRequestError(message)
          toast.error('同步請求失敗，仍會重新讀取', { description: message })
        }
      }
      setPhase('loading')
      return FluencyTidesAPI.getDashboard(true)
    },
    onSuccess: (fresh) => queryClient.setQueryData(DASHBOARD_KEY, fresh),
    onError: (err) => toast.error('重新整理失敗', { description: describeApiError(err).message }),
    onSettled: () => setPhase('idle'),
  })
  const syncAndReload = () => refresh.mutate({ sync: true })
  const reload = () => refresh.mutate({ sync: false })
  // 沒有資料時整頁讀不到，顯示錯誤；已經有資料時是背景重抓失敗，照樣顯示舊資料（燈號是紅燈）。
  // No data: the whole page failed. With data: a refetch failed; the old data stays and the light is red.
  const failure = isError ? describeApiError(error) : null
  const backendError = failure && !data ? failure : null
  // 燈號看最近一次讀取的結果：自動重抓或按「重新整理」，哪一次比最後一次拿到資料還晚失敗就是紅燈。
  // The light follows the latest attempt: red when a refetch or a manual refresh failed after the last data.
  const refreshFailedAt = refresh.isError ? refresh.submittedAt : 0
  const lastFailed = Math.max(isError ? errorUpdatedAt : 0, refreshFailedAt) > dataUpdatedAt
  const status = headerStatus(data, { lastFailed, syncRequestError })
  const updatedAt = data ? clockTime(data.generated_at) : null
  const busy = refresh.isPending

  return (
    <div className="space-y-6">
      {/* 不換行：窄螢幕有原因文字時「更新於」收進燈號的提示，綠燈（沒有原因）時照常顯示；按鈕只剩圖示。
          Never wraps: on narrow screens the time hides only when a reason is shown next to the light. */}
      <div className="flex items-center justify-between gap-3">
        <h2 className="shrink-0 text-3xl font-bold tracking-tight">總覽</h2>
        <div className="flex min-w-0 items-center gap-2 sm:gap-3">
          <StatusLight status={status} updatedAt={updatedAt} />
          {updatedAt && (
            <span
              className={cn('whitespace-nowrap text-xs text-muted-foreground', status.text && 'hidden sm:inline')}
              title="後端最多快取 60 秒"
            >
              更新於 {updatedAt}
            </span>
          )}
          <Button
            variant="outline"
            size="sm"
            className="shrink-0"
            onClick={syncAndReload}
            disabled={busy}
            aria-label={busy ? PHASE_LABELS[phase] : '同步 AnkiWeb 並重新讀取'}
            title="同步 AnkiWeb 並重新讀取"
          >
            <RefreshCw className={cn('h-4 w-4 sm:mr-2', busy && 'animate-spin')} aria-hidden />
            <span className="hidden sm:inline">{PHASE_LABELS[phase]}</span>
          </Button>
        </div>
      </div>

      {backendError ? (
        <div role="alert" className="flex items-center gap-2 rounded-lg border border-destructive/40 p-4 text-sm text-destructive">
          無法載入儀表板
          <InfoPopover label="無法載入儀表板的原因" tone="error">
            {backendError.message}
          </InfoPopover>
        </div>
      ) : null}

      <div className="grid gap-4 lg:grid-cols-2">
        {!backendError && (
          <>
            <TodaySection section={data?.today} onRetry={reload} retrying={busy} />
            <ReviewTrendSection section={data?.reviews} onRetry={reload} retrying={busy} />
            <CardCountsSection section={data?.counts} onRetry={reload} retrying={busy} />
            <PendingSection pending={data?.pending} />
          </>
        )}
        <SystemSection system={data?.system} generatedAt={data?.generated_at} backendError={backendError} />
        {!backendError && <CardBreakdownSection section={data?.counts} onRetry={reload} retrying={busy} />}
      </div>
    </div>
  )
}
