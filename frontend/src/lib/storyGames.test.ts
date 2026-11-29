import { describe, expect, it } from 'vitest'
import { gameFeatureLabels, gameSubtitle } from './storyGames'
import type { StoryGameSummary } from '../types/story'

const base: StoryGameSummary = {
  game_id: 'SenrenBanka',
  title: '千戀＊萬花',
  titles: { 'ja-JP': '千恋＊万花', 'zh-Hant': '千戀＊萬花' },
  build_id: 3,
  capabilities: { saves: true, thumbs: true, voices: true, bgm: true, annotations: ['cards'], route_presets: true, languages: ['ja-JP'] },
  card_types: [
    { card_type: 'core', label: '核心動詞', note_types: [] },
    { card_type: 'pair', label: '自他動詞', note_types: [] },
  ],
}

describe('gameSubtitle', () => {
  it('顯示和主標題不同的日文原名', () => {
    expect(gameSubtitle(base)).toBe('千恋＊万花')
  })
  it('和主標題一樣或沒有日文名時不顯示', () => {
    expect(gameSubtitle({ ...base, titles: { 'ja-JP': '千戀＊萬花' } })).toBeNull()
    expect(gameSubtitle({ ...base, titles: {} })).toBeNull()
  })
})

describe('gameFeatureLabels', () => {
  it('依固定順序列出有的功能', () => {
    expect(gameFeatureLabels(base)).toEqual(['語音', 'BGM', '存檔', '2 種卡片'])
  })
  it('沒有的功能不列', () => {
    const none = { ...base, capabilities: { ...base.capabilities, voices: false, bgm: false, saves: false }, card_types: [] }
    expect(gameFeatureLabels(none)).toEqual([])
  })
})
