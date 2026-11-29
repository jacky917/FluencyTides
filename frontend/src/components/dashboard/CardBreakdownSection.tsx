import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronDown } from 'lucide-react'
import { cardsLink, TABLE_LINK } from '../../lib/dashboard'
import { cn } from '../../lib/utils'
import type { DashboardCounts, DashboardSection } from '../../types/api'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '../ui/card'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '../ui/collapsible'
import { SectionErrorNotice, SectionSkeleton } from './parts'

/**
 * 依卡片類型、依頂層牌組的數量；預設收合，點標題展開。一律是整個收藏，不受卡片數量區塊的類型開關影響。
 * Counts per card type and per top-level deck, collapsed by default. Always the whole collection,
 * regardless of the card type toggles in the card counts section.
 * @param props.section - 後端的數量區塊；讀取中為 undefined。The section, or undefined while loading.
 * @param props.onRetry - 重新整理儀表板。Refreshes the dashboard.
 * @param props.retrying - 是否正在重新整理。Whether a refresh is running.
 * @returns 區塊 JSX。Section JSX.
 */
export function CardBreakdownSection({
  section,
  onRetry,
  retrying,
}: {
  section: DashboardSection<DashboardCounts> | undefined
  onRetry: () => void
  retrying: boolean
}) {
  const [open, setOpen] = useState(false)
  return (
    <Collapsible open={open} onOpenChange={setOpen} asChild>
      <Card className="min-w-0 lg:col-span-2">
        <CardHeader className={cn(open && 'pb-3')}>
          <CardTitle className="text-lg">
            <CollapsibleTrigger asChild>
              <button
                type="button"
                className={cn(
                  'group flex w-full items-center justify-between gap-3 rounded-sm text-left',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring',
                )}
              >
                依類型與牌組
                <ChevronDown
                  className="h-5 w-5 shrink-0 text-muted-foreground transition-transform group-data-[state=open]:rotate-180 motion-reduce:transition-none"
                  aria-hidden
                />
              </button>
            </CollapsibleTrigger>
          </CardTitle>
          <CardDescription>整個收藏的筆記與卡片怎麼分布</CardDescription>
        </CardHeader>
        <CollapsibleContent>
          <CardContent>
            {!section ? (
              <SectionSkeleton height="h-[12rem]" />
            ) : !section.ok ? (
              <SectionErrorNotice error={section.error} onRetry={onRetry} retrying={retrying} />
            ) : (
              <div className="grid gap-6 md:grid-cols-2">
                <TypeTable counts={section.data} />
                <DeckTable counts={section.data} />
              </div>
            )}
          </CardContent>
        </CollapsibleContent>
      </Card>
    </Collapsible>
  )
}

/**
 * 依卡片類型的筆記數與卡片數。
 * Notes and cards per card type.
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
            <th scope="col" className="whitespace-nowrap py-1.5 pl-3 text-right font-normal">卡片</th>
          </tr>
        </thead>
        <tbody>
          {counts.by_type.map((row) => (
            <tr key={row.handler ?? '(other)'} className="border-b last:border-b-0">
              <td className={cn('w-full max-w-0 truncate py-1.5 pr-2', !row.handler && 'text-muted-foreground')}>
                {row.title}
              </td>
              <td className="py-1.5 text-right tabular-nums">{row.notes.count.toLocaleString('zh-TW')}</td>
              <td className="py-1.5 pl-3 text-right tabular-nums">
                <Link to={cardsLink({ query: row.notes.query })} className={TABLE_LINK}>
                  {row.cards.toLocaleString('zh-TW')}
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
