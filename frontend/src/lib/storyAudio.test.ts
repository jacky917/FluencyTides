import { describe, expect, it } from 'vitest'
import {
  DEFAULT_AUTO_PREFS,
  DEFAULT_VOICE_PREFS,
  autoLineAction,
  autoNextNode,
  autoWaitMs,
  nextAutoStep,
  sanitizeAutoPrefs,
  sanitizeVoicePrefs,
} from './storyAudio'
import type { StoryGraph, StoryLine } from '../types/story'

const line = (seq: number, extra: Partial<StoryLine> = {}): StoryLine => ({
  line_id: 100 + seq, seq, kind: 'line', speaker: null, speakers: {}, texts: { 'ja-JP': 'あいう' }, voice: null,
  thumb: null, attrs: {}, annotations: {}, can_save: false, bgm: [], bgm_detect: null, bgm_may_change: false,
  ...extra,
} as StoryLine)

const graph = (nodes: [string, string][], edges: [string, string, string?][]): Pick<StoryGraph, 'nodes' | 'edges'> => ({
  nodes: nodes.map(([key, type]) => ({ key, tab: 't', type })) as StoryGraph['nodes'],
  edges: edges.map(([from, to, kind]) => ({ from, to, kind })) as StoryGraph['edges'],
})

describe('storyAudio 設定', () => {
  it('語音設定：預設、壞資料、音量夾住', () => {
    expect(sanitizeVoicePrefs(null)).toEqual(DEFAULT_VOICE_PREFS)
    expect(sanitizeVoicePrefs({ enabled: 'no', volume: 'x' })).toEqual(DEFAULT_VOICE_PREFS)
    expect(sanitizeVoicePrefs({ enabled: false, volume: 3 })).toEqual({ enabled: false, volume: 1 })
    expect(sanitizeVoicePrefs({ volume: -1 }).volume).toBe(0)
  })

  it('自動播放設定：預設、壞資料、超出範圍夾住', () => {
    expect(sanitizeAutoPrefs(undefined)).toEqual(DEFAULT_AUTO_PREFS)
    expect(sanitizeAutoPrefs({ voiceGap: Number.NaN, baseWait: '3' })).toEqual(DEFAULT_AUTO_PREFS)
    expect(sanitizeAutoPrefs({ voiceGap: -1, baseWait: 999, perChar: 0.1 })).toEqual({ voiceGap: 0, baseWait: 30, perChar: 0.1 })
  })
})

describe('autoWaitMs（沒有語音時的等待）', () => {
  it('基本等待＋每字等待 × 日文字數，不算空白；沒有日文時用繁中', () => {
    const prefs = { voiceGap: 0.5, baseWait: 2, perChar: 0.025 }
    expect(autoWaitMs(line(0, { texts: { 'ja-JP': 'あい う\n' } }), prefs)).toBe(2075)
    expect(autoWaitMs(line(0, { texts: { 'zh-Hant': '你好' } }), prefs)).toBe(2050)
    expect(autoWaitMs(line(0, { texts: {} }), prefs)).toBe(2000)
  })
})

describe('autoLineAction（一句怎麼處理）', () => {
  it('背景語音跳過、選項停下、有語音且沒關就播、其他等待', () => {
    expect(autoLineAction(line(0, { kind: 'bgv', voice: 'v' }), true)).toBe('skip')
    expect(autoLineAction(line(0, { kind: 'choice' }), true)).toBe('stop')
    expect(autoLineAction(line(0, { voice: 'v' }), true)).toBe('voice')
    expect(autoLineAction(line(0, { voice: 'v' }), false)).toBe('wait')
    expect(autoLineAction(line(0), true)).toBe('wait')
  })
})

describe('nextAutoStep（下一步）', () => {
  const loaded = [line(0), line(1), line(2)]
  it('已載入的下一句', () => {
    expect(nextAutoStep(loaded, 0, false)).toEqual({ type: 'line', line: loaded[1] })
  })
  it('讀完已載入的台詞：還有下一頁就讀，沒有就節點結束', () => {
    expect(nextAutoStep(loaded, 2, true)).toEqual({ type: 'load', seq: 3 })
    expect(nextAutoStep(loaded, 2, false)).toEqual({ type: 'end' })
  })
})

describe('autoNextNode（節點播完後接哪個節點）', () => {
  it('只有一條往前的出路時接著播，不算 back 邊', () => {
    const g = graph([['a', 'scene'], ['m', 'merge'], ['b', 'scene']], [['a', 'm'], ['m', 'b'], ['a', 'x', 'back']])
    expect(autoNextNode(g, 'a')).toBe('m')
    expect(autoNextNode(g, 'm')).toBe('b')
  })
  it('多條出路、沒有出路、選項、條件分歧、路線出口、結局停下', () => {
    const g = graph(
      [['a', 'scene'], ['b', 'scene'], ['c', 'choice'], ['d', 'condition'], ['e', 'route_exit'], ['f', 'ending']],
      [['a', 'b'], ['a', 'c'], ['c', 'a'], ['d', 'a'], ['e', 'a'], ['f', 'a']],
    )
    for (const key of ['a', 'b', 'c', 'd', 'e', 'f', 'missing']) expect(autoNextNode(g, key)).toBeNull()
  })
})
