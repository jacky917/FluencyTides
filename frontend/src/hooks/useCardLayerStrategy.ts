import { useLocalStorage } from './useStoredState'
import { DEFAULT_CARD_LAYER_STRATEGY, parseCardLayerStrategy, type CardLayerStrategy } from '../lib/cardLayers'

/** 存卡面外框策略的 localStorage 鍵。The localStorage key. */
const CARD_LAYER_KEY = 'pref_card_layers'

/**
 * 卡面外框的策略（`lib/cardLayers.ts`），存在這個瀏覽器，其他分頁改了也會同步。The card-frame strategy.
 * @returns 策略與設定函式。The strategy and its setter.
 */
export function useCardLayerStrategy() {
  // 存下來的值還沒驗證過，讀出一律經過 parse
  const [stored, setStored] = useLocalStorage<unknown>(CARD_LAYER_KEY, DEFAULT_CARD_LAYER_STRATEGY)
  const strategy = parseCardLayerStrategy(stored)
  const setStrategy = (next: CardLayerStrategy) => setStored(next)
  return { strategy, setStrategy }
}
