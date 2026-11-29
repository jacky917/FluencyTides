import { cardsLink } from '../../lib/dashboard'
import type { DashboardSection, DashboardToday } from '../../types/api'
import { SectionCard, SectionErrorNotice, SectionSkeleton, StatTile } from './parts'

/**
 * 今日：今天到期（依每日上限）的新卡、學習中、複習，與今天已複習的次數。
 * Today: what is due (after the daily limits) and how many reviews are done.
 * @param props.section - 後端的今日區塊；讀取中為 undefined。The section, or undefined while loading.
 * @param props.onRetry - 重新整理儀表板。Refreshes the dashboard.
 * @param props.retrying - 是否正在重新整理。Whether a refresh is running.
 * @returns 區塊 JSX。Section JSX.
 */
export function TodaySection({
  section,
  onRetry,
  retrying,
}: {
  section: DashboardSection<DashboardToday> | undefined
  onRetry: () => void
  retrying: boolean
}) {
  // 讀到時才有 data；讀不到的原因在 section.error。data exists only when the section was read
  const data = section?.ok ? section.data : undefined
  const due = data ? data.new.count + data.learn.count + data.review.count : 0
  return (
    <SectionCard
      title="今日"
      description={
        data ? `今天還有 ${due.toLocaleString('zh-TW')} 張待複習（依牌組的每日上限，與 Anki 主畫面一致）` : '今天的待複習與已複習數量'
      }
    >
      {!section ? (
        <SectionSkeleton height="h-[11.5rem] sm:h-[5.5rem]" />
      ) : !section.ok ? (
        <SectionErrorNotice error={section.error} onRetry={onRetry} retrying={retrying} />
      ) : (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <StatTile
            label="新卡"
            value={section.data.new.count}
            to={cardsLink({ query: section.data.new.query })}
            title="今天還能學的新卡（已套用每日上限）；點進去列出所有新卡"
          />
          <StatTile
            label="學習中"
            value={section.data.learn.count}
            to={cardsLink({ query: section.data.learn.query })}
            title="今天到期的學習中卡片"
          />
          <StatTile
            label="複習"
            value={section.data.review.count}
            to={cardsLink({ query: section.data.review.query })}
            title="今天還剩的複習卡（已套用每日上限）；點進去列出所有到期的複習卡"
          />
          <StatTile
            label="今天已複習"
            value={section.data.reviewed.count}
            hint="次"
            to={cardsLink({ query: section.data.reviewed.query })}
            title="今天答過的次數（依 Anki 的換日時間）；點進去列出今天答過的卡"
          />
        </div>
      )}
    </SectionCard>
  )
}
