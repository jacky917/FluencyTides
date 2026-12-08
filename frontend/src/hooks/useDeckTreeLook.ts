import { useLocalStorage } from './useStoredState'
import { DEFAULT_DECK_TREE_LOOK, parseDeckTreeLook, type DeckTreeLookSetting } from '../lib/deckTreeLooks'

/** 存牌組樹外觀的 localStorage 鍵。The localStorage key. */
const DECK_TREE_LOOK_KEY = 'pref_deck_tree_look'

/**
 * 牌組樹的外觀設定（`lib/deckTreeLooks.ts`），存在這個瀏覽器，其他分頁改了也會同步。The deck tree look setting.
 * @returns 設定與設定函式。The setting and its setter.
 */
export function useDeckTreeLook() {
  // 存下來的值還沒驗證過，讀出一律經過 parse
  const [stored, setStored] = useLocalStorage<unknown>(DECK_TREE_LOOK_KEY, DEFAULT_DECK_TREE_LOOK)
  const look = parseDeckTreeLook(stored)
  const setLook = (next: DeckTreeLookSetting) => setStored(next)
  return { look, setLook }
}
