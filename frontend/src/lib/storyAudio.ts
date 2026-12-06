/**
 * 劇情流程圖的語音音量與自動播放規則（純函式，可以在 node 環境測試；計畫書 §9）。
 * Voice volume and auto-play rules for the story flowchart (pure, testable).
 *
 * - 語音設定 `pref_story_voice`：`{enabled, volume}`，預設開啟、100%（遊戲 `default.tjs` 的 `voicevolume = 100`）。
 *   BGM 的設定在 `lib/storyBgm`（`pref_story_bgm`）。
 * - 自動播放設定 `pref_story_auto`：`{voiceGap, baseWait, perChar}`（秒）。有語音的句子播完後等 `voiceGap`；
 *   沒有語音的句子等 `baseWait + perChar × 日文字數`。預設照遊戲的「普通」：頁尾等待 2 秒、每字 25 毫秒。
 * - 每一句怎麼處理（{@link autoLineAction}）：背景語音跳過、選項停下、有語音且語音沒關就播語音、其他等待。
 * - 下一步（{@link nextAutoStep}）：下一句、讀下一頁、或節點結束。節點結束後只有一條出路時接著播下一個節點
 *   （{@link autoNextNode}）；選項、條件分歧、多條出路、路線出口、結局停下。
 *
 * - Voice settings live in `pref_story_voice` (on, 100% by default); BGM
 *   settings are in `lib/storyBgm`.
 * - Auto-play waits `voiceGap` after a voice ends, or `baseWait + perChar ×
 *   characters` for a line without voice; the defaults follow the games'
 *   "normal" auto speed.
 * - Background voices are skipped and choices stop the run; a node with a
 *   single way out continues into the next node.
 */

import type { StoryGraph, StoryLine } from '../types/story'

/** 語音設定的 localStorage 鍵。The voice settings key. */
export const VOICE_PREFS_KEY = 'pref_story_voice'

/** 自動播放設定的 localStorage 鍵。The auto-play settings key. */
export const AUTO_PREFS_KEY = 'pref_story_auto'

/** 語音設定。Voice settings. */
export interface VoicePrefs {
  /** 是否打開（關掉＝靜音）。Whether voices are audible. */
  enabled: boolean
  /** 音量 0～1。Volume, 0–1. */
  volume: number
}

/** 預設：開啟、音量 100%（遊戲的 `voicevolume = 100`）。Defaults: on, 100%. */
export const DEFAULT_VOICE_PREFS: VoicePrefs = { enabled: true, volume: 1 }

/** 自動播放設定（秒）。Auto-play settings, in seconds. */
export interface AutoPrefs {
  /** 語音播完後再等幾秒。Wait after a voice ends. */
  voiceGap: number
  /** 沒有語音時的基本等待。Base wait for a line without voice. */
  baseWait: number
  /** 沒有語音時每個字再加幾秒。Extra wait per character. */
  perChar: number
}

/** 預設：語音後 0.5 秒；沒有語音 2 秒＋每字 0.025 秒（遊戲的普通速度）。Defaults. */
export const DEFAULT_AUTO_PREFS: AutoPrefs = { voiceGap: 0.5, baseWait: 2, perChar: 0.025 }

/** 每個等待欄位的範圍（設定表單與清理共用）。Allowed range of each wait field. */
export const AUTO_LIMITS: Readonly<Record<keyof AutoPrefs, { min: number; max: number; step: number }>> = {
  voiceGap: { min: 0, max: 10, step: 0.1 },
  baseWait: { min: 0, max: 30, step: 0.1 },
  perChar: { min: 0, max: 0.5, step: 0.005 },
}

function record(raw: unknown): Record<string, unknown> {
  return typeof raw === 'object' && raw !== null ? (raw as Record<string, unknown>) : {}
}

function clampedNumber(value: unknown, min: number, max: number, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : fallback
}

/**
 * 整理存的語音設定：缺欄位或型別不對的用預設值，音量夾在 0～1。
 * Sanitizes stored voice settings.
 * @param raw - localStorage 讀到的值（任何型別）。The stored value.
 * @returns 可以用的設定。Usable settings.
 */
export function sanitizeVoicePrefs(raw: unknown): VoicePrefs {
  const obj = record(raw)
  return {
    enabled: typeof obj.enabled === 'boolean' ? obj.enabled : DEFAULT_VOICE_PREFS.enabled,
    volume: clampedNumber(obj.volume, 0, 1, DEFAULT_VOICE_PREFS.volume),
  }
}

/**
 * 整理存的自動播放設定：缺欄位或型別不對的用預設值，超出範圍的夾住（見 {@link AUTO_LIMITS}）。
 * Sanitizes stored auto-play settings.
 * @param raw - localStorage 讀到的值（任何型別）。The stored value.
 * @returns 可以用的設定。Usable settings.
 */
export function sanitizeAutoPrefs(raw: unknown): AutoPrefs {
  const obj = record(raw)
  const field = (key: keyof AutoPrefs) =>
    clampedNumber(obj[key], AUTO_LIMITS[key].min, AUTO_LIMITS[key].max, DEFAULT_AUTO_PREFS[key])
  return { voiceGap: field('voiceGap'), baseWait: field('baseWait'), perChar: field('perChar') }
}

/**
 * 沒有語音的一句要等幾毫秒：基本等待＋每字等待 × 日文字數（不算空白；沒有日文時用繁中）。
 * How long a line without voice waits, in milliseconds.
 * @param line - 台詞。The line.
 * @param prefs - 自動播放設定。The settings.
 * @returns 毫秒。Milliseconds.
 */
export function autoWaitMs(line: Pick<StoryLine, 'texts'>, prefs: AutoPrefs): number {
  const text = line.texts['ja-JP'] ?? line.texts['zh-Hant'] ?? ''
  const chars = [...text.replace(/\s/g, '')].length
  return Math.round((prefs.baseWait + prefs.perChar * chars) * 1000)
}

/**
 * 自動播放對一句的處理。What auto-play does with a line.
 *
 * - `skip`：背景語音，直接跳到下一句。A background voice; move on.
 * - `stop`：選項，停下等使用者選。A choice; stop.
 * - `voice`：播語音，播完再等。Play the voice, then wait.
 * - `wait`：等一段時間（{@link autoWaitMs}）。Wait.
 */
export type AutoLineAction = 'skip' | 'stop' | 'voice' | 'wait'

/**
 * 決定自動播放怎麼處理這一句。Decides what auto-play does with a line.
 * @param line - 台詞。The line.
 * @param voiceOn - 有語音素材來源而且語音沒關。Whether voices can be heard.
 * @returns 見 {@link AutoLineAction}。See {@link AutoLineAction}.
 */
export function autoLineAction(line: Pick<StoryLine, 'kind' | 'voice'>, voiceOn: boolean): AutoLineAction {
  if (line.kind === 'bgv') return 'skip'
  if (line.kind === 'choice') return 'stop'
  return voiceOn && line.voice ? 'voice' : 'wait'
}

/** 自動播放的下一步。The next auto-play step. */
export type AutoStep =
  | { type: 'line'; line: StoryLine }
  | { type: 'load'; seq: number }
  | { type: 'end' }

/**
 * 這一句之後的下一步：已載入的下一句；還有下一頁時讀下一頁（`seq` 是要等的那句）；都沒有時節點結束。
 * The step after a line: the next loaded line, the next page, or the end.
 * @param loaded - 已載入的台詞（依 `seq` 排序）。The loaded lines, by seq.
 * @param seq - 目前這句的 `seq`。The current line's seq.
 * @param hasNextPage - 還有沒有下一頁。Whether more pages exist.
 * @returns 下一步。The step.
 */
export function nextAutoStep(loaded: readonly StoryLine[], seq: number, hasNextPage: boolean): AutoStep {
  const line = loaded.find((l) => l.seq > seq)
  if (line) return { type: 'line', line }
  return hasNextPage ? { type: 'load', seq: seq + 1 } : { type: 'end' }
}

/** 到這些節點就停下（要玩家選、依條件分歧，或劇情結束）。Node types that stop auto-play. */
const STOP_TYPES = new Set(['choice', 'condition', 'route_exit', 'ending'])

/**
 * 節點播完後接著播哪個節點：只有一條往前的出路（不算 `back` 邊）時是那個節點；選項、條件分歧、多條出路、
 * 路線出口、結局都回 null（停下）。
 * The node to continue into: the single way forward, or null to stop.
 * @param graph - 劇情圖。The graph.
 * @param nodeKey - 播完的節點。The finished node.
 * @returns 下一個節點的鍵，或 null。The next node key, or null.
 */
export function autoNextNode(graph: Pick<StoryGraph, 'nodes' | 'edges'>, nodeKey: string): string | null {
  const node = graph.nodes.find((n) => n.key === nodeKey)
  if (!node || STOP_TYPES.has(node.type)) return null
  const out = graph.edges.filter((e) => e.from === nodeKey && e.kind !== 'back')
  return out.length === 1 ? out[0].to : null
}
