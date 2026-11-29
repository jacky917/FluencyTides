import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import { toast } from 'sonner'
import { FluencyTidesAPI } from '../api/client'
import { Button } from '../components/ui/button'
import { CardCountsSection } from '../components/dashboard/CardCountsSection'
import { PendingSection } from '../components/dashboard/PendingSection'
import { ReviewTrendSection } from '../components/dashboard/ReviewTrendSection'
import { SystemSection } from '../components/dashboard/SystemSection'
import { TodaySection } from '../components/dashboard/TodaySection'
import { describeApiError } from '../lib/apiError'
import { clockTime, failedParts } from '../lib/dashboard'
import { cn } from '../lib/utils'

/** 儀表板的 query key。The dashboard's query key. */
const DASHBOARD_KEY = ['dashboard'] as const
/** 和後端快取一樣長：這段時間內不重抓。Matches the backend cache. */
const STALE_MS = 60_000

/**
 * 頁首的狀態燈號：
 * - 閃爍的紅燈：最近一次讀取失敗（整頁讀不到、背景重抓或按重新整理失敗）。
 * - 黃燈：後端讀得到，但裡面有部分服務出問題（例如 Anki 連不上），滑過時列出是哪些。
 * - 綠燈：全部正常；灰燈：第一次讀取中。
 * 燈號旁有隱藏文字與滑過說明，不只靠顏色。
 * The header light: pulsing red when the last fetch failed, amber when the backend answered but some
 * parts failed (listed in the tooltip), green when all is well, grey while loading.
 * @param props.loaded - 是否已經有資料。Whether there is data.
 * @param props.failed - 最近一次讀取是否失敗。Whether the last fetch failed.
 * @param props.issues - 後端讀得到時出問題的部分。The parts that failed.
 * @returns 燈號 JSX。Light JSX.
 */
function BackendStatus({ loaded, failed, issues }: { loaded: boolean; failed: boolean; issues: string[] }) {
  let label = '連線中'
  let className = 'bg-muted-foreground/40 animate-pulse'
  if (failed) {
    label = '後端連不上或回應錯誤'
    className = 'bg-destructive animate-pulse'
  } else if (issues.length > 0) {
    label = `部分服務異常：${issues.join('、')}`
    className = 'bg-status-warning'
  } else if (loaded) {
    label = '全部正常'
    className = 'bg-status-good'
  }
  return (
    <span role="status" title={label} className="flex items-center">
      <span className={cn('h-2.5 w-2.5 rounded-full', className)} aria-hidden />
      <span className="sr-only">{label}</span>
    </span>
  )
}

/**
 * 儀表板（總覽）：今日、複習趨勢、卡片數量、待處理、系統狀態
 * （`docs/archive/dashboard_stats_FEAT_2026-11-28.md`）。每個區塊各自顯示讀不到的原因，其他照常。
 * The dashboard: each section shows its own failure while the rest stay visible.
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
  const refresh = useMutation({
    mutationFn: () => FluencyTidesAPI.getDashboard(true),
    onSuccess: (fresh) => queryClient.setQueryData(DASHBOARD_KEY, fresh),
    onError: (err) => toast.error('重新整理失敗', { description: describeApiError(err).message }),
  })
  const retry = () => refresh.mutate()
  // 沒有資料時整頁讀不到；已經有資料時是背景重抓失敗，照樣顯示舊資料但要說清楚。
  // No data: the whole page failed. With data: a background refetch failed, so say the data is old.
  const failure = isError ? describeApiError(error) : null
  const backendError = failure && !data ? failure : null
  const staleError = failure && data ? failure.message : null
  // 燈號看最近一次讀取的結果：自動重抓或按「重新整理」，哪一次比最後一次拿到資料還晚失敗就是紅燈。
  // The light follows the latest attempt: red when a refetch or a manual refresh failed after the last data.
  const refreshFailedAt = refresh.isError ? refresh.submittedAt : 0
  const lastFailed = Math.max(isError ? errorUpdatedAt : 0, refreshFailedAt) > dataUpdatedAt

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-3xl font-bold tracking-tight">總覽</h2>
        <div className="flex items-center gap-3">
          <BackendStatus loaded={Boolean(data)} failed={lastFailed} issues={data ? failedParts(data) : []} />
          {data && (
            <span className="text-xs text-muted-foreground" title="後端最多快取 60 秒">
              更新於 {clockTime(data.generated_at)}
            </span>
          )}
          {staleError && (
            <span role="status" className="text-xs text-warning-foreground" title={staleError}>
              自動更新失敗，顯示的是舊資料
            </span>
          )}
          <Button variant="outline" size="sm" onClick={retry} disabled={refresh.isPending}>
            <RefreshCw className={cn('mr-2 h-4 w-4', refresh.isPending && 'animate-spin')} aria-hidden />
            重新整理
          </Button>
        </div>
      </div>

      {backendError ? (
        <div role="alert" className="rounded-lg border border-destructive/40 p-4 text-sm text-destructive">
          讀不到儀表板：{backendError.message}
        </div>
      ) : null}

      <div className="grid gap-4 lg:grid-cols-2">
        {!backendError && (
          <>
            <TodaySection section={data?.today} onRetry={retry} retrying={refresh.isPending} />
            <ReviewTrendSection section={data?.reviews} onRetry={retry} retrying={refresh.isPending} />
            <CardCountsSection section={data?.counts} onRetry={retry} retrying={refresh.isPending} />
            <PendingSection pending={data?.pending} />
          </>
        )}
        <SystemSection system={data?.system} generatedAt={data?.generated_at} backendError={backendError} />
      </div>
    </div>
  )
}
