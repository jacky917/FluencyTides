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
import { clockTime } from '../lib/dashboard'
import { cn } from '../lib/utils'

/** 儀表板的 query key。The dashboard's query key. */
const DASHBOARD_KEY = ['dashboard'] as const
/** 和後端快取一樣長：這段時間內不重抓。Matches the backend cache. */
const STALE_MS = 60_000

/**
 * 儀表板（總覽）：今日、複習趨勢、卡片數量、待處理、系統狀態
 * （`docs/wip/dashboard_stats_FEAT_2026-11-28.md`）。每個區塊各自顯示讀不到的原因，其他照常。
 * The dashboard: each section shows its own failure while the rest stay visible.
 * @returns 儀表板頁面 JSX。Dashboard page JSX.
 */
export default function Dashboard() {
  const queryClient = useQueryClient()
  const { data, isError, error } = useQuery({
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

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-3xl font-bold tracking-tight">總覽</h2>
          <p className="mt-2 text-muted-foreground">今天的複習、卡片數量與系統狀態。數字點下去會到卡片頁列出那些卡。</p>
        </div>
        <div className="flex items-center gap-3">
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
