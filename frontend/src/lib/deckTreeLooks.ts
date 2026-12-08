/**
 * 牌組樹的外觀（2026-12-08 草圖 `docs/wip/mockups/deck_tree_styles_mockup.html`）：卡片頁與知識圖譜的牌組樹
 * 怎麼畫，手機與電腦（同大綱樣式：疊成一欄算手機）分開選，預設都是原本的樣子；存在這個瀏覽器。
 * 與 React 無關，方便測試。
 *
 * The deck tree look, chosen per device, the original one by default. React-free.
 */

import type { OutlineDevice } from './outlineStyles'

/** 目錄的一項：代號、標題與說明（設定頁顯示）。A catalogue entry. */
interface CatalogueEntry {
  readonly id: string
  readonly label: string
  readonly description: string
}

/** 所有外觀，依設定頁的顯示順序。The looks, in display order. */
export const DECK_TREE_LOOKS = [
  { id: 'plain', label: '預設', description: '原本的樣子' },
  { id: 'groups', label: '分組清單', description: '像 iOS 設定：每個最上層牌組一個圓角群組，子牌組是群組裡的列' },
  { id: 'lines', label: '樹狀連接線', description: '用直線把子牌組連到上層，每列有資料夾圖示' },
  { id: 'tiles', label: '一層一層進入', description: '像「檔案」App：一次看一層，牌組是大磚塊，點「›」進下一層' },
  { id: 'compact', label: '緊湊清單', description: '有資料夾圖示，選取的牌組整列藍底白字' },
] as const satisfies readonly CatalogueEntry[]

/** 外觀的代號。A look's id. */
export type DeckTreeLook = (typeof DECK_TREE_LOOKS)[number]['id']

/** 預設：原本的樣子。The default. */
export const DEFAULT_DECK_TREE_LOOK: DeckTreeLook = 'plain'

/** 使用者的設定：手機與電腦各一個外觀。The user's settings, one look per device. */
export type DeckTreeLookSettings = Readonly<Record<OutlineDevice, DeckTreeLook>>

/** 預設設定：兩邊都是原本的樣子。The defaults. */
export const DEFAULT_DECK_TREE_LOOK_SETTINGS: DeckTreeLookSettings = Object.freeze({
  mobile: DEFAULT_DECK_TREE_LOOK,
  desktop: DEFAULT_DECK_TREE_LOOK,
})

/**
 * 一個值整理成外觀：不認得的（包括已經拿掉的「跟著大綱樣式」「一列一個框」）一律當預設。
 * Normalizes one value; unknown ones, removed looks included, become the default.
 * @param raw - 值。The value.
 * @returns 外觀。The look.
 */
export function parseDeckTreeLook(raw: unknown): DeckTreeLook {
  return DECK_TREE_LOOKS.some((option: CatalogueEntry) => option.id === raw)
    ? (raw as DeckTreeLook)
    : DEFAULT_DECK_TREE_LOOK
}

/**
 * 存下來的設定整理成完整的設定。舊版只存一個外觀（字串），手機與電腦都用它；缺的、壞掉的用預設補上。
 * Normalizes the stored settings; an old single look applies to both devices.
 * @param raw - 存下來的值。The stored value.
 * @returns 設定。The settings.
 */
export function parseDeckTreeLookSettings(raw: unknown): DeckTreeLookSettings {
  if (typeof raw === 'string') {
    const look = parseDeckTreeLook(raw)
    return { mobile: look, desktop: look }
  }
  const cell = (device: OutlineDevice): DeckTreeLook =>
    typeof raw === 'object' && raw !== null && Object.prototype.hasOwnProperty.call(raw, device)
      ? parseDeckTreeLook((raw as Record<string, unknown>)[device])
      : DEFAULT_DECK_TREE_LOOK
  return { mobile: cell('mobile'), desktop: cell('desktop') }
}

/** 牌組名稱的分隔符號（與 `deckTree.ts` 相同）。The deck name separator. */
const SEPARATOR = '::'

/**
 * 牌組的上一層；最上層的牌組與「全部牌組」（null）的上一層是 null。The parent of a deck.
 * @param deck - 牌組完整名稱；null 為全部牌組。The deck, or null for all.
 * @returns 上一層的完整名稱，或 null。The parent, or null.
 */
export function parentDeck(deck: string | null): string | null {
  if (deck === null) return null
  const at = deck.lastIndexOf(SEPARATOR)
  return at < 0 ? null : deck.slice(0, at)
}

/**
 * 「一層一層進入」選取的牌組改變後，要顯示哪一層：選的是目前這一層本身，或是這一層底下的牌組時不動；
 * 否則（從別處選了牌組、建了新牌組）換到選取牌組所在的那一層，看得到它。
 * The level to show after the selection changes: unchanged when the selection is the level itself or one
 * of its decks, otherwise the level that holds the selection.
 * @param level - 目前顯示的這一層（它的子牌組）；null 為最上層。The level shown, or null for the top.
 * @param selected - 選取的牌組；null 為全部牌組。The selected deck.
 * @returns 要顯示的這一層。The level to show.
 */
export function tileLevelFor(level: string | null, selected: string | null): string | null {
  if (selected !== null && selected === level) return level
  // 這一層底下的牌組，上一層就是這一層：結果和不動一樣
  return parentDeck(selected)
}
