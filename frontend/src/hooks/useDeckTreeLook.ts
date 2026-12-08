import { useLocalStorage } from './useStoredState'
import {
  DEFAULT_DECK_TREE_LOOK_SETTINGS,
  parseDeckTreeLookSettings,
  type DeckTreeLook,
} from '../lib/deckTreeLooks'
import type { OutlineDevice } from '../lib/outlineStyles'

/** 存牌組樹外觀的 localStorage 鍵。The localStorage key. */
const DECK_TREE_LOOK_KEY = 'pref_deck_tree_look'

/**
 * 牌組樹的外觀設定（`lib/deckTreeLooks.ts`，手機與電腦各一個），存在這個瀏覽器，其他分頁改了也會同步。
 * The deck tree look settings, one per device.
 * @returns 設定與設定函式。The settings and their setter.
 */
export function useDeckTreeLook() {
  // 存下來的值還沒驗證過（可能是舊版只存一個外觀的字串），讀出一律經過 parse
  const [stored, setStored] = useLocalStorage<unknown>(DECK_TREE_LOOK_KEY, DEFAULT_DECK_TREE_LOOK_SETTINGS)
  const looks = parseDeckTreeLookSettings(stored)
  const setLook = (device: OutlineDevice, look: DeckTreeLook) => setStored({ ...looks, [device]: look })
  return { looks, setLook }
}
