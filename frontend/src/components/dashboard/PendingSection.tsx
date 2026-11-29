import { Link } from 'react-router-dom'
import { FilePenLine, Flame } from 'lucide-react'
import { InfoPopover } from '../shared/InfoPopover'
import { cardsLink, DRAFT_STATUS_LABELS } from '../../lib/dashboard'
import { createFormPath, readRememberedSearch } from '../../lib/cardBrowse'
import { TINT_HOVER } from '../../lib/interactionStyles'
import { cn } from '../../lib/utils'
import type { DashboardPending } from '../../types/api'
import { SectionCard, SectionSkeleton } from './parts'

/** 待處理的一列（整列是連結）。One pending item, a link. */
const ROW = cn(
  'flex items-center gap-3 rounded-lg border p-3 text-sm transition-colors hover:border-tint-border',
  'focus-visible:border-focus focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring',
  TINT_HOVER,
)

/**
 * 待處理：全站共用的建卡草稿、頑固卡。都沒有時說「目前沒有待處理事項」，不把區塊藏起來；讀不到的項目說明原因。
 * Pending items: the creation draft and leech cards. With nothing pending it says so rather than
 * hiding the section; an item that could not be read says why.
 * @param props.pending - 後端的待處理區塊；讀取中為 undefined。The pending items, or undefined while loading.
 * @returns 區塊 JSX。Section JSX.
 */
export function PendingSection({ pending }: { pending: DashboardPending | undefined }) {
  if (!pending) {
    return (
      <SectionCard title="待處理" description="需要你處理的事項">
        <SectionSkeleton height="h-[7rem]" />
      </SectionCard>
    )
  }
  const { draft, draft_error: draftError, leeches } = pending
  const leechCount = leeches.ok ? leeches.data : null
  const empty = !draft && !draftError && leeches.ok && leeches.data.count === 0
  return (
    <SectionCard title="待處理" description="需要你處理的事項">
      <ul className="space-y-2">
        {draft && (
          <li>
            <Link to={createFormPath('/', '', readRememberedSearch())} className={ROW}>
              <FilePenLine className="h-4 w-4 shrink-0" aria-hidden />
              <span className="min-w-0 flex-1">
                建卡草稿：{draft.title}
                <span className="ml-2 text-muted-foreground">{DRAFT_STATUS_LABELS[draft.status] ?? draft.status}</span>
              </span>
            </Link>
          </li>
        )}
        {draftError && (
          <li className="flex items-center gap-1.5 text-sm text-muted-foreground">
            無法讀取建卡草稿
            <InfoPopover label="無法讀取建卡草稿的原因" tone="warn">
              {draftError}
            </InfoPopover>
          </li>
        )}
        {leechCount && leechCount.count > 0 && (
          <li>
            <Link to={cardsLink({ query: leechCount.query })} className={ROW} title="Anki 標了 leech 的卡：答錯太多次">
              <Flame className="h-4 w-4 shrink-0" aria-hidden />
              <span className="min-w-0 flex-1">
                頑固卡 <span className="font-semibold tabular-nums">{leechCount.count.toLocaleString('zh-TW')}</span> 張
              </span>
            </Link>
          </li>
        )}
        {!leeches.ok && (
          <li className="flex items-center gap-1.5 text-sm text-muted-foreground">
            無法讀取頑固卡
            <InfoPopover label="無法讀取頑固卡的原因" tone="warn">
              {leeches.error.message}
            </InfoPopover>
          </li>
        )}
        {empty && <li className="py-2 text-sm text-muted-foreground">目前沒有待處理事項</li>}
      </ul>
    </SectionCard>
  )
}
