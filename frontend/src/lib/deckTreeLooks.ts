/**
 * 牌組樹的外觀（2026-12-08 草圖 `docs/wip/mockups/deck_tree_styles_mockup.html`）：卡片頁與知識圖譜的牌組樹
 * 怎麼畫。預設跟著「大綱樣式」（預設→沒有框，卡片→一列一個框），也可以固定選一種；存在這個瀏覽器。
 * 與 React 無關，方便測試。
 *
 * The deck tree look: follows the outline style by default, or one fixed look. React-free.
 */

/** 目錄的一項：代號、標題與說明（設定頁顯示）。A catalogue entry. */
interface CatalogueEntry {
  readonly id: string
  readonly label: string
  readonly description: string
}

/** 所有外觀，依設定頁的顯示順序。The looks, in display order. */
export const DECK_TREE_LOOKS = [
  { id: 'outline', label: '跟著大綱樣式', description: '大綱樣式選「預設」時沒有框，選「卡片」時一列一個框' },
  { id: 'plain', label: '預設', description: '原本的樣子，沒有框' },
  { id: 'boxes', label: '一列一個框', description: '每個牌組一個有邊框的框，展開箭頭在框外' },
  { id: 'groups', label: '分組清單', description: '像 iOS 設定：每個最上層牌組一個圓角群組，子牌組是群組裡的列' },
  { id: 'lines', label: '樹狀連接線', description: '沒有框，用直線把子牌組連到上層，每列有資料夾圖示' },
  { id: 'tiles', label: '一層一層進入', description: '像「檔案」App：一次看一層，牌組是大磚塊，點「›」進下一層' },
  { id: 'compact', label: '緊湊清單', description: '沒有框、有資料夾圖示，選取的牌組整列藍底白字' },
] as const satisfies readonly CatalogueEntry[]

/** 設定的值（含「跟著大綱樣式」）。The setting's values. */
export type DeckTreeLookSetting = (typeof DECK_TREE_LOOKS)[number]['id']

/** 實際畫出來的外觀（「跟著大綱樣式」換算之後）。A look actually drawn. */
export type DeckTreeLook = Exclude<DeckTreeLookSetting, 'outline'>

/** 預設：跟著大綱樣式。The default. */
export const DEFAULT_DECK_TREE_LOOK: DeckTreeLookSetting = 'outline'

/**
 * 存下來的值整理成設定：不認得的一律當預設。Normalizes a stored value.
 * @param raw - 存下來的值。The stored value.
 * @returns 設定。The setting.
 */
export function parseDeckTreeLook(raw: unknown): DeckTreeLookSetting {
  return DECK_TREE_LOOKS.some((option: CatalogueEntry) => option.id === raw)
    ? (raw as DeckTreeLookSetting)
    : DEFAULT_DECK_TREE_LOOK
}

/**
 * 設定換算成實際的外觀。Resolves the setting into a look.
 * @param setting - 設定。The setting.
 * @param boxed - 大綱樣式的牌組樹有沒有框（「卡片」樣式）。Whether the outline style draws boxes.
 * @returns 外觀。The look.
 */
export function resolveDeckTreeLook(setting: DeckTreeLookSetting, boxed: boolean): DeckTreeLook {
  if (setting !== 'outline') return setting
  return boxed ? 'boxes' : 'plain'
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
