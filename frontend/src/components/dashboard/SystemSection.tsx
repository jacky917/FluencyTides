import { capabilityLabel, GLOBAL_TITLES } from '../../lib/capabilityRoutes'
import { relativeTime, shortSha } from '../../lib/dashboard'
import type { DashboardSystem } from '../../types/api'
import { SectionCard, SectionSkeleton, StatusLine } from './parts'

/**
 * 系統狀態：後端與部署版本、AnkiConnect、最後一次 AnkiWeb 同步、語料資料庫、全域模型。
 * 整個儀表板讀不到時（後端連不上）也顯示，只有「後端」那一列。
 * System status; when the whole dashboard fails, only the backend line is shown.
 * @param props.system - 後端的系統狀態；讀取中為 undefined。The status, or undefined while loading.
 * @param props.generatedAt - 這份狀態算出的時間（算相對時間用）。When it was computed.
 * @param props.backendError - 整個儀表板讀不到的原因與 HTTP 狀態（沒有回應時沒有狀態）。
 *   Why the dashboard could not be read, with the HTTP status when there was a response.
 * @returns 區塊 JSX。Section JSX.
 */
export function SystemSection({
  system,
  generatedAt,
  backendError,
}: {
  system: DashboardSystem | undefined
  generatedAt: string | undefined
  backendError: { message: string; status?: number } | null
}) {
  if (backendError) {
    return (
      <SectionCard title="系統狀態">
        <ul className="divide-y">
          <StatusLine
            name="後端"
            tone="error"
            status={backendError.status ? `回應錯誤（HTTP ${backendError.status}）` : '連不上'}
            detail={backendError.message}
          />
        </ul>
      </SectionCard>
    )
  }
  if (!system || !generatedAt) {
    return (
      <SectionCard title="系統狀態">
        <SectionSkeleton height="h-[14rem]" />
      </SectionCard>
    )
  }
  const sha = shortSha(system.git_sha)
  const { anki, last_sync: sync, database } = system
  // 相對時間以這份狀態算出的時間為準（可能來自 60 秒的快取）。Relative to when the status was computed.
  const now = new Date(generatedAt)
  return (
    <SectionCard title="系統狀態">
      <ul className="divide-y">
        <StatusLine name="後端" tone="ok" status="正常" detail={sha ? `版本 ${sha}` : '本機執行'} />
        <StatusLine
          name="AnkiConnect"
          tone={anki.reachable ? 'ok' : 'error'}
          status={anki.reachable ? '連得到' : '連不上'}
          detail={anki.reachable ? `v${anki.version}，往返 ${anki.latency_ms} ms` : anki.error}
        />
        <StatusLine
          name="AnkiWeb 同步"
          tone={!sync ? 'idle' : sync.ok ? 'ok' : 'warn'}
          status={!sync ? '還沒同步過' : sync.ok ? `${relativeTime(sync.at, now)}成功` : `${relativeTime(sync.at, now)}失敗`}
          detail={!sync ? '後端啟動後還沒有同步；建卡、改卡時會自動同步' : sync.error}
        />
        <StatusLine
          name="語料資料庫"
          tone={database.reachable ? 'ok' : 'error'}
          status={database.reachable ? '連得到' : '連不上'}
          detail={database.error}
        />
        {system.models.map((model) => (
          <StatusLine
            key={`${model.route_key}/${model.capability}`}
            name={`${GLOBAL_TITLES[model.route_key] ?? model.route_key}`}
            to="/tools"
            tone={model.problem ? 'warn' : 'ok'}
            status={model.label}
            detail={[capabilityLabel(model.capability), model.problem].filter(Boolean).join('：')}
          />
        ))}
        {system.models.length > 0 && !system.models_db_ok && (
          <li className="py-2 text-xs text-muted-foreground">讀不到存的模型設定，上面顯示的是 .env 的預設。</li>
        )}
        {system.models.length === 0 && (
          <StatusLine name="模型" to="/tools" tone="warn" status="讀不到" detail={system.models_error ?? '到工具設定頁查看'} />
        )}
      </ul>
    </SectionCard>
  )
}
