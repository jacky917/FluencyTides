import { callLine, shortSha, syncLine, type StatusLineContent } from '../../lib/dashboard'
import type { DashboardSystem } from '../../types/api'
import { SectionCard, SectionSkeleton, StatusLine } from './parts'

/** AnkiConnect 探測失敗時的狀態文字。The AnkiConnect line when the probe failed. */
const ANKI_FAILURES = {
  unreachable: { tone: 'error', status: '連不上' },
  timeout: { tone: 'error', status: '沒有回應' },
  error: { tone: 'warn', status: '回應異常' },
} as const

/**
 * 系統狀態：後端與部署版本、AnkiConnect、最後一次 AnkiWeb 同步、語料資料庫、文字 LLM 與語音評分能不能用。
 * 紅色只給完全連不上（Anki），其他問題是黃色（`docs/wip/dashboard_health_FEAT_2026-11-29.md` D6）。
 * 整個儀表板讀不到時（後端連不上）也顯示，只有「後端」那一列。
 * System status; red only when Anki cannot be reached at all, amber for other problems. When the whole
 * dashboard fails, only the backend line is shown.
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
  const { anki, database } = system
  // 相對時間以這份狀態算出的時間為準（記憶體裡的部分每次重新讀）。Relative to when the status was computed.
  const now = new Date(generatedAt)
  const ankiLine: StatusLineContent = anki.reachable
    ? { tone: 'ok', status: '連得到', detail: `v${anki.version}，往返 ${anki.latency_ms} ms` }
    : { ...ANKI_FAILURES[anki.kind], detail: anki.error }
  const sync = syncLine(system.last_sync, now)
  const text = callLine(system.text_llm, now)
  const speech = callLine(system.speech_eval, now)
  return (
    <SectionCard title="系統狀態">
      <ul className="divide-y">
        <StatusLine name="後端" tone="ok" status="正常" detail={sha ? `版本 ${sha}` : '本機執行'} />
        <StatusLine name="AnkiConnect" {...ankiLine} />
        <StatusLine name="AnkiWeb 同步" {...sync} />
        <StatusLine
          name="語料資料庫"
          tone={database.reachable ? 'ok' : 'warn'}
          status={database.reachable ? '連得到' : '連不上'}
          detail={database.error}
        />
        <StatusLine name="文字 LLM" to="/tools" {...text} />
        <StatusLine name="語音評分" to="/tools" {...speech} />
        {system.llm_settings_error && (
          <li className="py-2 text-xs text-muted-foreground">讀不到模型設定，無法檢查：{system.llm_settings_error}</li>
        )}
      </ul>
    </SectionCard>
  )
}
