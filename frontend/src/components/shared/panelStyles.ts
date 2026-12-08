/**
 * 分欄頁面中各面板共用的樣式。Shared styles of the split-layout panels.
 */

/** 自己捲動的面板，標題列固定在上方。Sticky header of a self-scrolling panel. */
export const STICKY_HEADER = 'sticky top-0 z-10 bg-card rounded-t-lg'

/**
 * 黏在捲動區頂端的半透明毛玻璃列（像 AnkiMobile 頂端那樣）：內容捲上去時從它底下透出來、帶模糊。
 * 不支援 `backdrop-filter` 的瀏覽器改用較不透明的底色，文字才看得清楚。
 * A sticky translucent frosted bar; content scrolls underneath it.
 */
export const GLASS_STICKY_BAR =
  'sticky top-0 z-10 border-b border-border/60 bg-card/90 backdrop-blur-xl backdrop-saturate-150 ' +
  'supports-[backdrop-filter]:bg-card/65'

/** 卡片瀏覽頁右欄（卡面、建卡表單）不並排時的最大寬度。Max width of the viewer column when stacked. */
export const STACKED_VIEWER_MAX_WIDTH = 'max-w-[48rem]'

/**
 * 面板自己捲動（並排時填滿高度、自己捲動）時的 class。
 * The class of a panel that scrolls itself.
 * @param scrollable - 是否自己捲動。Whether it scrolls itself.
 * @returns class，或 undefined。The class.
 */
export function panelScrollClass(scrollable: boolean): string | undefined {
  return scrollable ? 'h-full overflow-auto' : undefined
}
