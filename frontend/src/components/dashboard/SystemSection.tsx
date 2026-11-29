import { InfoPopover } from '../shared/InfoPopover'
import { callLine, shortSha, syncLine, type StatusLineContent } from '../../lib/dashboard'
import type { DashboardSystem } from '../../types/api'
import { SectionCard, SectionSkeleton, StatusLine } from './parts'

/** AnkiConnect 檢查失敗時的狀態文字。The AnkiConnect line when the probe failed. */
const ANKI_FAILURES = {
  unreachable: { tone: 'error', status: '無法連線' },
  timeout: { tone: 'error', status: '無回應' },
  error: { tone: 'warn', status: '回應異常' },
} as const satisfies Record<string, Pick<StatusLineContent, 'tone' | 'status'>>
/** 不認得的失敗原因一律當成連不上（往「有問題」那邊顯示）。Unknown kinds show as unreachable. */
const ANKI_UNKNOWN_FAILURE = ANKI_FAILURES.unreachable

/**
 * 系統狀態：後端與部署版本、AnkiConnect、最後一次 AnkiWeb 同步、語料資料庫、文字 LLM 與語音評分能不能用。
 * 紅色只給現在完全連不上或沒有回應（後端、AnkiConnect），其他問題與過去的同步紀錄是黃色
 * （`docs/wip/dashboard_health_FEAT_2026-11-29.md` D6）。
 * 整個儀表板讀不到時（後端無法連線）也顯示，只有「後端」那一列。
 * System status; red only when the backend or AnkiConnect cannot be reached right now, amber for other problems
 * and for past syncs. When the whole
 * dashboard fails, only the backend line is shown.
 * @param props.system - 後端的系統狀態；讀取中為 undefined。The status, or undefined while loading.
 * @param props.generatedAt - 這份回應算出的時間，算相對時間用；可能是快取的時間，同步與模型呼叫的時間可能比它晚
 *   （`relativeTime` 對未來的時間顯示「剛剛」）。When the response was computed, possibly cached.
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
            status={backendError.status ? `回應錯誤（HTTP ${backendError.status}）` : '無法連線'}
            explain={backendError.message}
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
  // generated_at 可能是快取的時間；同步與模型呼叫是這次重新讀的，可能比它晚，relativeTime 會顯示「剛剛」。
  // generated_at may be cached; the live parts can be later, which relativeTime shows as "just now".
  const now = new Date(generatedAt)
  const ankiLine: StatusLineContent = anki.reachable
    ? { tone: 'ok', status: '已連線', detail: `v${anki.version}・延遲 ${anki.latency_ms} ms` }
    : { ...(ANKI_FAILURES[anki.kind] ?? ANKI_UNKNOWN_FAILURE), detail: null, explain: anki.error }
  const sync = syncLine(system.last_sync, now)
  const text = callLine(system.text_llm, now)
  const speech = callLine(system.speech_eval, now)
  return (
    <SectionCard title="系統狀態">
      <ul className="divide-y">
        <StatusLine name="後端" tone="ok" status="運作中" detail={sha ? `版本 ${sha}` : '本機開發環境'} />
        <StatusLine name="AnkiConnect" {...ankiLine} />
        <StatusLine name="AnkiWeb 同步" {...sync} />
        <StatusLine
          name="語料資料庫"
          tone={database.reachable ? 'ok' : 'warn'}
          status={database.reachable ? '已連線' : '無法連線'}
          explain={database.error ?? undefined}
        />
        <StatusLine name="文字 LLM" to="/tools" {...text} />
        <StatusLine name="語音評分" to="/tools" {...speech} />
        {system.llm_settings_error && (
          <li className="flex items-center gap-1.5 py-2 text-xs text-muted-foreground">
            無法讀取模型設定，已略過設定檢查
            <InfoPopover label="無法讀取模型設定的原因" tone="warn">
              {system.llm_settings_error}
            </InfoPopover>
          </li>
        )}
      </ul>
    </SectionCard>
  )
}
