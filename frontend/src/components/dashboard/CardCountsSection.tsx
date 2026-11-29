import { Link } from 'react-router-dom'
import { cardsLink, stateSegments } from '../../lib/dashboard'
import { cn } from '../../lib/utils'
import type { DashboardCounts, DashboardSection } from '../../types/api'
import { SectionCard, SectionErrorNotice, SectionSkeleton, StatTile } from './parts'

/** 表格裡可點的數字或名稱。A link inside the tables. */
const TABLE_LINK = 'underline-offset-4 hover:text-tint-foreground hover:underline'

/**
 * 卡片數量：總數、新增、狀態分布，以及依卡片類型、依頂層牌組的數量。
 * Card counts: totals, recent additions, the state breakdown, and counts per card type and per deck.
 * @param props.section - 後端的數量區塊；讀取中為 undefined。The section, or undefined while loading.
 * @param props.onRetry - 重新整理儀表板。Refreshes the dashboard.
 * @param props.retrying - 是否正在重新整理。Whether a refresh is running.
 * @returns 區塊 JSX。Section JSX.
 */
export function CardCountsSection({
  section,
  onRetry,
  retrying,
}: {
  section: DashboardSection<DashboardCounts> | undefined
  onRetry: () => void
  retrying: boolean
}) {
  return (
    <SectionCard title="卡片數量" description="整個收藏（全部牌組）" className="lg:col-span-2">
      {!section ? (
        <SectionSkeleton height="h-[24rem]" />
      ) : !section.ok ? (
        <SectionErrorNotice error={section.error} onRetry={onRetry} retrying={retrying} />
      ) : (
        <div className="space-y-6">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <StatTile label="筆記" value={section.data.notes} title="收藏中的筆記數" />
            <StatTile
              label="卡片"
              value={section.data.cards}
              to={cardsLink({})}
              title="收藏中的卡片數；一則筆記可能產生多張卡"
            />
            <StatTile
              label="最近 7 天新增"
              value={section.data.added_7.count}
              unit="張卡"
              to={cardsLink({ query: section.data.added_7.query })}
            />
            <StatTile
              label="最近 30 天新增"
              value={section.data.added_30.count}
              unit="張卡"
              to={cardsLink({ query: section.data.added_30.query })}
            />
          </div>
          <StateBreakdown counts={section.data} />
          <div className="grid gap-6 md:grid-cols-2">
            <TypeTable counts={section.data} />
            <DeckTable counts={section.data} />
          </div>
        </div>
      )}
    </SectionCard>
  )
}

/**
 * 卡片狀態的分布：一條堆疊橫條，下面是每一段的名稱、數量與比例（顏色不單獨傳達意思）。
 * The state breakdown: one stacked bar, with every segment named and counted below it.
 * @param props.counts - 卡片數量。The counts.
 * @returns 分布 JSX。Breakdown JSX.
 */
function StateBreakdown({ counts }: { counts: DashboardCounts }) {
  const segments = stateSegments(counts.states, counts.cards)
  const visible = segments.filter((segment) => segment.count > 0)
  return (
    <div>
      <h4 className="mb-2 text-sm font-medium">依狀態</h4>
      {visible.length > 0 ? (
        <div className="flex h-3 w-full gap-0.5" aria-hidden>
          {visible.map((segment) => (
            <div
              key={segment.key}
              className={cn('min-w-1 first:rounded-l last:rounded-r', segment.swatch)}
              style={{ flexGrow: segment.count, flexBasis: 0 }}
              title={`${segment.label}：${segment.count.toLocaleString('zh-TW')} 張`}
            />
          ))}
        </div>
      ) : (
        <div className="h-3 w-full rounded bg-muted" aria-hidden />
      )}
      <ul className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 text-sm sm:grid-cols-3 lg:grid-cols-6">
        {segments.map((segment) => (
          <li key={segment.key} className="min-w-0">
            <Link to={cardsLink({ query: segment.query })} className={cn('flex items-center gap-1.5', TABLE_LINK)}>
              <span className={cn('h-2.5 w-2.5 shrink-0 rounded-sm', segment.swatch)} aria-hidden />
              <span title={segment.hint}>{segment.label}</span>
            </Link>
            <div className="pl-4 tabular-nums">
              {segment.count.toLocaleString('zh-TW')}
              <span className="ml-1 text-xs text-muted-foreground">{Math.round(segment.share * 100)}%</span>
            </div>
          </li>
        ))}
        {counts.states.other > 0 && (
          <li className="min-w-0" title="不屬於以上任何狀態的卡">
            <div className="text-muted-foreground">其他</div>
            <div className="tabular-nums">{counts.states.other.toLocaleString('zh-TW')}</div>
          </li>
        )}
      </ul>
    </div>
  )
}

/**
 * 依卡片類型的筆記數。
 * Notes per card type.
 * @param props.counts - 卡片數量。The counts.
 * @returns 表格 JSX。Table JSX.
 */
function TypeTable({ counts }: { counts: DashboardCounts }) {
  return (
    <div className="min-w-0">
      <h4 className="mb-2 text-sm font-medium">依卡片類型</h4>
      <table className="w-full text-sm">
        <thead className="text-xs text-muted-foreground">
          <tr className="border-b">
            <th scope="col" className="py-1.5 text-left font-normal">類型</th>
            <th scope="col" className="whitespace-nowrap py-1.5 text-right font-normal">筆記</th>
          </tr>
        </thead>
        <tbody>
          {counts.by_type.map((row) => (
            <tr key={row.handler ?? '(other)'} className="border-b last:border-b-0">
              <td className={cn('py-1.5 pr-2', !row.handler && 'text-muted-foreground')}>{row.title}</td>
              <td className="py-1.5 text-right tabular-nums">
                <Link to={cardsLink({ query: row.notes.query })} className={TABLE_LINK}>
                  {row.notes.count.toLocaleString('zh-TW')}
                </Link>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/**
 * 依頂層牌組的卡片數與今天到期數。
 * Cards and today's due count per top-level deck.
 * @param props.counts - 卡片數量。The counts.
 * @returns 表格 JSX。Table JSX.
 */
function DeckTable({ counts }: { counts: DashboardCounts }) {
  return (
    <div className="min-w-0">
      <h4 className="mb-2 text-sm font-medium">依頂層牌組</h4>
      <table className="w-full text-sm">
        <thead className="text-xs text-muted-foreground">
          <tr className="border-b">
            <th scope="col" className="py-1.5 text-left font-normal">牌組</th>
            <th scope="col" className="whitespace-nowrap py-1.5 text-right font-normal">卡片</th>
            <th scope="col" className="whitespace-nowrap py-1.5 pl-3 text-right font-normal" title="依每日上限">
              今天到期
            </th>
          </tr>
        </thead>
        <tbody>
          {counts.by_deck.map((row) => (
            <tr key={row.name} className="border-b last:border-b-0">
              <td className="w-full max-w-0 truncate py-1.5 pr-2" title={row.name}>
                <Link to={cardsLink({ deck: row.name })} className={TABLE_LINK}>
                  {row.name}
                </Link>
              </td>
              <td className="py-1.5 text-right tabular-nums">{row.cards.toLocaleString('zh-TW')}</td>
              <td className={cn('py-1.5 pl-3 text-right tabular-nums', row.due === 0 && 'text-muted-foreground')}>
                {row.due.toLocaleString('zh-TW')}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
