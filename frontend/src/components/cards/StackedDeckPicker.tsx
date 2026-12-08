import type { ReactNode } from 'react'
import { ChevronDown, FolderTree } from 'lucide-react'
import { cn } from '../../lib/utils'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '../ui/collapsible'

/** {@link StackedPicker} 的 props。Props of {@link StackedPicker}. */
interface StackedPickerProps {
  /** 列首的圖示。The leading icon. */
  icon: ReactNode
  /** 名稱（「牌組」、「篩選」）。The name. */
  label: string
  /** 目前選的內容，收起時顯示在名稱後面（太長就截斷）。The current choice, shown when collapsed. */
  value: string
  /** 是否展開（由呼叫端保存：版面模式改變會重新掛載）。Whether it is open. */
  open: boolean
  onOpen: (open: boolean) => void
  /** 展開後顯示的內容。The content shown when open. */
  children: ReactNode
  /**
   * 內容貼齊螢幕兩邊（抵掉頁面的左右留白，`App.tsx` 的 `p-4 md:p-6`）；內容自己要拿掉左右外框。
   * Lets the content span the screen edge to edge, cancelling the page padding.
   */
  bleed?: boolean
}

/**
 * 疊成一欄（手機）時收成一列的選擇區塊：平常只顯示名稱與目前選的內容，點開才出現內容（有展開動畫），
 * 選好了由呼叫端收起。這樣卡片清單在第一個畫面就看得到。牌組與篩選條件共用。
 * A collapsible picker row of the stacked layout: shows the current choice, opens into its content.
 * @returns 選擇區塊 JSX。The picker.
 */
export function StackedPicker({ icon, label, value, open, onOpen, children, bleed = false }: StackedPickerProps) {
  return (
    <Collapsible open={open} onOpenChange={onOpen}>
      <CollapsibleTrigger className="group flex w-full items-center gap-2 rounded-xl border bg-card px-4 py-3 text-left text-card-foreground shadow-sm transition-colors hover:bg-accent">
        <span className="shrink-0 text-muted-foreground [&>svg]:h-4 [&>svg]:w-4">{icon}</span>
        <span className="shrink-0 text-sm text-muted-foreground">{label}</span>
        <span className="min-w-0 flex-1 truncate text-sm font-medium" title={value}>
          {value}
        </span>
        <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground transition-transform group-data-[state=open]:rotate-180 motion-reduce:transition-none" />
      </CollapsibleTrigger>
      {/* 內距讓內容的外框、陰影與焦點框不被收合動畫的 overflow 裁掉；貼齊兩邊時裁切範圍也跟著到螢幕邊 */}
      <CollapsibleContent className={cn('motion-reduce:animate-none', bleed && '-mx-4 md:-mx-6')}>
        <div className={bleed ? 'pb-0.5 pt-2' : 'p-0.5 pt-2'}>{children}</div>
      </CollapsibleContent>
    </Collapsible>
  )
}

/** {@link StackedDeckPicker} 的 props。Props of {@link StackedDeckPicker}. */
interface StackedDeckPickerProps {
  /** 選取的牌組；null 為全部牌組。The selected deck, or null for all. */
  deck: string | null
  /** 是否展開（由呼叫端保存：版面模式改變會重新掛載）。Whether it is open. */
  open: boolean
  onOpen: (open: boolean) => void
  /** 展開後顯示的牌組樹。The deck tree shown when open. */
  children: ReactNode
}

/**
 * 疊成一欄（手機）時的牌組選擇（`docs/wip/cards_page_revamp_FEAT_2026-11-23.md` D7）：平常收成一列，只顯示
 * 目前的牌組；點開才出現牌組樹，選了牌組由呼叫端收起。
 * The deck picker of the stacked layout: one row showing the deck, opening into the deck tree.
 * @returns 牌組選擇 JSX。The picker.
 */
export function StackedDeckPicker({ deck, open, onOpen, children }: StackedDeckPickerProps) {
  return (
    // 牌組樹在手機上貼齊螢幕兩邊（DeckTreePanel 在手機上拿掉左右外框），長名稱多一點空間
    <StackedPicker icon={<FolderTree />} label="牌組" value={deck ?? '全部牌組'} open={open} onOpen={onOpen} bleed>
      {children}
    </StackedPicker>
  )
}
