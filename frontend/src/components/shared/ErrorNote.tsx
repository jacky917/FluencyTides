import { describeApiError, failureAdvice } from '../../lib/apiError'

/**
 * 面板中的錯誤提示。後端有說失敗類型（連不上、設定有誤、額度用完…）時多一行下一步。
 * An inline error in a panel, with a next step when the backend names the failure kind.
 * @param props.title - 標題。Title.
 * @param props.error - 錯誤。The error.
 * @returns 提示 JSX。Error JSX.
 */
export function ErrorNote({ title, error }: { title: string; error: unknown }) {
  const info = describeApiError(error)
  const advice = failureAdvice(info.kind, info.errorCode)
  return (
    <div role="alert" className="rounded-md border border-destructive/50 bg-destructive/10 px-3 py-2 text-sm">
      <p className="font-semibold text-destructive">{title}</p>
      <p className="[overflow-wrap:anywhere]">{info.message}</p>
      {advice && <p className="mt-1 text-xs text-muted-foreground">{advice}</p>}
    </div>
  )
}
