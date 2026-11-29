/**
 * `/story` 遊戲清單卡片要顯示的文字：副標題與功能標籤。
 * Text for the `/story` game cards: the subtitle and the feature labels.
 */

import type { StoryGameSummary } from '../types/story'

/**
 * 副標題：日文原名，和主標題一樣時不重複顯示。
 * The Japanese title, or null when it equals the main title.
 * @param game - 遊戲。The game.
 * @returns 副標題或 null。The subtitle or null.
 */
export function gameSubtitle(game: StoryGameSummary): string | null {
  const ja = game.titles['ja-JP']
  return ja && ja !== game.title ? ja : null
}

/**
 * 功能標籤：語音、BGM、存檔、卡片類型數（沒有的不列）。
 * Feature labels for what the game's flowchart offers.
 * @param game - 遊戲。The game.
 * @returns 標籤，依固定順序。The labels in a fixed order.
 */
export function gameFeatureLabels(game: StoryGameSummary): string[] {
  const labels: string[] = []
  if (game.capabilities.voices) labels.push('語音')
  if (game.capabilities.bgm) labels.push('BGM')
  if (game.capabilities.saves) labels.push('存檔')
  if (game.card_types.length) labels.push(`${game.card_types.length} 種卡片`)
  return labels
}
