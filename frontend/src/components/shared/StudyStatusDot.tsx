import { STUDY_STATUS_DOT, STUDY_STATUS_LABEL, isStudyStatus } from '../../lib/studyStatus'
import type { StudyStatus } from '../../types/api'
import { cn } from '../../lib/utils'

/**
 * 學習狀態的色點（大綱的「卡片」樣式，`outline_shared_component` D8）：滑鼠移上去看文字，螢幕閱讀器讀文字。
 * 不認得的狀態（或沒有）不畫。
 * A study status dot with its label as a tooltip and for screen readers; nothing for an unknown status.
 * @param props.status - 學習狀態（主題樹節點的是字串；未知時為 null）。The status.
 * @param props.className - 額外的 class。Extra classes.
 * @returns 色點 JSX，或 null。The dot, or null.
 */
export function StudyStatusDot({ status, className }: { status: StudyStatus | string | null | undefined; className?: string }) {
  if (!isStudyStatus(status)) return null
  const label = STUDY_STATUS_LABEL[status]
  return (
    <span className={cn('inline-flex shrink-0 items-center', className)} title={label}>
      <span className={cn('h-2.5 w-2.5 rounded-full', STUDY_STATUS_DOT[status])} aria-hidden />
      <span className="sr-only">{label}</span>
    </span>
  )
}
