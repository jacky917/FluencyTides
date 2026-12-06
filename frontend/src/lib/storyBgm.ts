/**
 * 台詞抽屜的 BGM 顯示規則（純函式，可以在 node 環境測試）。
 * BGM display rules for the line drawer (pure, testable without a DOM).
 *
 * - 曲名跟著抽屜的台詞語言，退回規則和說話者一樣：「繁」顯示繁中曲名、沒有時退回日文；「日」與「雙語」
 *   顯示日文曲名、沒有時退回繁中；兩種都沒有（例：標題畫面的曲子）顯示代號。
 * - 播放鍵與頁首的 BGM 控制只在 `capabilities.bgm` 為 true 時出現。
 * - 什麼時候播哪首（計畫書 docs/wip/story_bgm_playback_FEAT_2026-12-06.md §6，照遊戲原版）：進遊戲頁播標題畫面
 *   BGM（網址帶 `node=` 時直接播那個節點的）；點節點換成節點第一句的曲子，沒有台詞的節點沿用目前的曲子；
 *   點選台詞或播那句語音時換成那句的曲子，那句遊戲沒有 BGM 時淡出靜音；選項列例外，沿用目前的曲子
 *   （選項畫面不換曲，而且千恋＊万花、ドラクリオット！的 BGM 是從存檔讀的，選項列不會有）。
 * - 設定（開關、音量）存在 localStorage `pref_story_bgm`，三款遊戲共用；預設開啟、音量 50%（遊戲的
 *   `bgmvolume = 50`）。
 *
 * - Titles follow the drawer's text mode with the speaker fallback: zh-Hant
 *   mode prefers the Chinese title, other modes the Japanese one; the code is
 *   the last resort.
 * - The play controls exist only when `capabilities.bgm` is true.
 * - What plays when follows the original games: the title BGM on entering,
 *   a node's opening track on selecting it (nodes without lines keep the
 *   current track), a line's track on selecting or voicing it (silence when
 *   the line has none, except choice rows, which keep the current track).
 * - Settings live in localStorage `pref_story_bgm`; on at 50% by default.
 */

import type { StoryBgmMap, StoryCapabilities, StoryLine, StoryLineBgm } from '../types/story'

/** 抽屜的台詞語言（同 `StoryLineDrawer` 的 `TextMode`）。The drawer's text mode. */
export type BgmTextMode = 'both' | 'ja-JP' | 'zh-Hant'

/**
 * `bgm_detect` 的說明（提示框用，見語料庫計畫書的 `game_lines` 欄位表）；不在表裡的值原樣顯示。
 * Labels for `bgm_detect` (see the corpus plan's column table).
 */
const DETECT_LABEL: Record<string, string> = {
  A: '直接監看到',
  實測: '逐句驗證確認',
  B推定: '由曲名浮窗推得（推定）',
}

/**
 * 一首 BGM 在目前語言的曲名。A track's title in the current text mode.
 * @param track - 曲目。The track.
 * @param mode - 抽屜的台詞語言。The text mode.
 * @returns 曲名；兩種語言都沒有時是代號。The title, or the code when none.
 */
export function bgmTrackTitle(track: Pick<StoryLineBgm, 'code' | 'titles'>, mode: BgmTextMode): string {
  const ja = track.titles['ja-JP']
  const zh = track.titles['zh-Hant']
  return (mode === 'zh-Hant' ? zh || ja : ja || zh) || track.code
}

/**
 * 依 `ord` 排好的曲目（後端已排序；這裡再排一次，避免依賴回應順序）。Tracks in `ord` order.
 * @param line - 台詞。The line.
 * @returns 曲目（新陣列）。The tracks (a new array).
 */
export function bgmTracks(line: Pick<StoryLine, 'bgm'>): StoryLineBgm[] {
  return [...(line.bgm ?? [])].sort((a, b) => a.ord - b.ord)
}

/**
 * BGM 的提示框文字：每首一行（代號、鑑賞編號、各語言曲名），再加上偵測方式與「可能切換」。
 * Tooltip text: one row per track, then how it was detected and whether it may change.
 * @param line - 台詞。The line.
 * @returns 多行文字；沒有 BGM 時是空字串。Multi-line text, or '' when no BGM.
 */
export function bgmTooltip(line: Pick<StoryLine, 'bgm' | 'bgm_detect' | 'bgm_may_change'>): string {
  const tracks = bgmTracks(line)
  if (!tracks.length) return ''
  const rows = tracks.map((t) => {
    const titles = [t.titles['ja-JP'], t.titles['zh-Hant']].filter(Boolean).join(' / ')
    const gallery = t.gallery_no !== null ? `（鑑賞 No.${t.gallery_no}）` : ''
    return `BGM ${t.code}${gallery}${titles ? `：${titles}` : ''}`
  })
  if (line.bgm_detect) rows.push(`判定：${DETECT_LABEL[line.bgm_detect] ?? line.bgm_detect}`)
  if (line.bgm_may_change || tracks.length > 1) rows.push('這句播放中 BGM 會切換')
  return rows.join('\n')
}

/**
 * 能不能顯示 BGM 播放鍵：只看後端的 `capabilities.bgm`。Whether to render the BGM play control.
 * @param caps - 遊戲的功能開關。The game's capabilities.
 * @returns 是否顯示。Whether to show it.
 */
export function canPlayBgm(caps: Pick<StoryCapabilities, 'bgm'>): boolean {
  return caps.bgm === true
}

/** BGM 設定的 localStorage 鍵（三款遊戲共用）。localStorage key of the BGM settings. */
export const BGM_PREFS_KEY = 'pref_story_bgm'

/** BGM 設定。BGM settings. */
export interface BgmPrefs {
  /** 是否播放。Whether BGM plays. */
  enabled: boolean
  /** 音量 0～1。Volume, 0–1. */
  volume: number
}

/** 預設：開啟、音量 50%（三款遊戲 `default.tjs` 都是 `bgmvolume = 50`）。Defaults: on, 50%. */
export const DEFAULT_BGM_PREFS: BgmPrefs = { enabled: true, volume: 0.5 }

/**
 * 整理存的設定：缺欄位或型別不對的欄位用預設值，音量夾在 0～1。
 * Sanitizes stored settings: bad fields fall back to the defaults.
 * @param raw - localStorage 讀到的值（任何型別）。The stored value.
 * @returns 可以用的設定。Usable settings.
 */
export function sanitizeBgmPrefs(raw: unknown): BgmPrefs {
  const obj = typeof raw === 'object' && raw !== null ? (raw as Record<string, unknown>) : {}
  const enabled = typeof obj.enabled === 'boolean' ? obj.enabled : DEFAULT_BGM_PREFS.enabled
  const volume = typeof obj.volume === 'number' && Number.isFinite(obj.volume)
    ? Math.min(1, Math.max(0, obj.volume))
    : DEFAULT_BGM_PREFS.volume
  return { enabled, volume }
}

/**
 * `bgm-map` 裡一首曲子的名稱：照台詞語言取曲名；沒有曲名時，標題畫面的曲子顯示「標題畫面」，其他顯示代號。
 * A track's display name; untitled title-screen music reads 「標題畫面」.
 * @param map - BGM 對應表。The BGM map.
 * @param code - 曲目代號。The code.
 * @param mode - 台詞語言。The text mode.
 * @returns 名稱。The name.
 */
export function bgmMapTitle(map: StoryBgmMap | undefined, code: string, mode: BgmTextMode): string {
  const track = map?.tracks[code]
  const title = bgmTrackTitle({ code: '', titles: track?.titles ?? {} }, mode)
  if (title) return title
  return map?.entry === code ? '標題畫面' : code
}

/**
 * 進遊戲頁時要播的曲子：網址的節點有對應就播它的，否則播標題畫面 BGM。
 * The track on entering the page: the URL node's, else the title BGM.
 * @param map - BGM 對應表。The BGM map.
 * @param nodeKey - 網址的節點。The URL node.
 * @returns 曲目代號；null 表示靜音。The code, or null for silence.
 */
export function entryTrack(map: StoryBgmMap, nodeKey: string | null): string | null {
  const own = nodeTrack(map, nodeKey)
  return own === undefined ? map.entry : own
}

/**
 * 選取節點時要播的曲子。The track for a selected node.
 * @param map - BGM 對應表。The BGM map.
 * @param nodeKey - 節點；null 表示沒有選取。The node, or null.
 * @returns 曲目代號；null 表示靜音（遊戲在那裡沒有 BGM）；undefined 表示沿用目前的曲子（沒有選取、
 *   或沒有台詞的節點）。The code, null for silence, undefined to keep the current track.
 */
export function nodeTrack(map: StoryBgmMap, nodeKey: string | null): string | null | undefined {
  if (nodeKey === null || !Object.prototype.hasOwnProperty.call(map.nodes, nodeKey)) return undefined
  return map.nodes[nodeKey]
}

/**
 * 點選或播放一句台詞時要播的曲子：那句 `ord = 0` 的曲子（那句讀到時正在播的）。那句沒有 BGM 時靜音
 * （魔女的夜宴是逐句實測確認、千戀＊萬花與ドラクリオット！是存檔裡讀到沒有 BGM）；選項列不是讀到的位置，
 * 沒有 BGM 時沿用目前的曲子。
 * The track for a selected or voiced line: its `ord = 0` track; null
 * (silence) when the line has none, except a choice row, which keeps the
 * current track.
 * @param line - 台詞。The line.
 * @returns 曲目代號、null（靜音）或 undefined（沿用）。The code, null, or undefined.
 */
export function lineTrack(line: Pick<StoryLine, 'bgm' | 'kind'>): string | null | undefined {
  const first = bgmTracks(line)[0]
  if (first) return first.code
  return line.kind === 'choice' ? undefined : null
}
