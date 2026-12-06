/**
 * 劇情流程圖 API 的型別（後端 `app/schemas/story.py`）。劇情圖本身的型別在流程圖模組。
 * Story API types; graph types live in the flowchart module.
 */

export type { StoryGraph, StoryNode, StoryEdge, StoryTab } from '@/features/graph-views/engines/story-flowchart'

/** 前端依此決定要顯示哪些功能。Feature switches. */
export interface StoryCapabilities {
  saves: boolean
  thumbs: boolean
  /** 有素材來源、可以播放台詞語音（`GET .../voices/{voice}`）。Whether voices can be played. */
  voices: boolean
  /**
   * 可以播放 BGM（`GET .../bgm/{code}`）：只有遊戲設定打開 `bgm_audio`、而且有素材來源時才是 true。
   * 目前 BGM 音檔還沒有（在遊戲的加密封包裡，不解包），所以一律 false。
   * BGM playback; only when the game config enables `bgm_audio` and an asset source exists.
   */
  bgm: boolean
  annotations: string[]
  route_presets: boolean
  languages: string[]
}

/** 一種卡片類型。A card type. */
export interface StoryCardType {
  card_type: string
  label: string
  note_types: string[]
}

/** `GET /story/games` 的一項。One game. */
export interface StoryGameSummary {
  game_id: string
  title: string
  titles: Record<string, string>
  build_id: number
  capabilities: StoryCapabilities
  card_types: StoryCardType[]
}

/** 存檔欄位。A save slot. */
export interface StorySaveSlot {
  id: string
  label: string
  filename: string
}

/** `GET /story/games/{game}`。The manifest. */
export interface StoryManifest {
  game_id: string
  titles: Record<string, string>
  build_id: number
  capabilities: StoryCapabilities
  languages: { code: string; label: string }[]
  line_attrs: { key: string; label: string; kind: 'flag' | 'text' }[]
  annotation_kinds: string[]
  card_types: StoryCardType[]
  save_slots: StorySaveSlot[]
  save_install_hint: string | null
  route_presets: string[]
  default_theme: string | null
  stats: Record<string, unknown>
}

/** 劇情圖回應（多一個 `build_id`）。The graph response. */
export type StoryGraphResponse = import('@/features/graph-views/engines/story-flowchart').StoryGraph & { build_id: number }

/** 各節點的註記統計與搜尋索引。Annotation stats and index. */
export interface StoryAnnotations {
  build_id: number
  /** `{node_key: {kind: {子分類: 數量}}}` */
  nodes: Record<string, Record<string, Record<string, number>>>
  /** `{kind: {索引名: {詞: [node_key]}}}` */
  index: Record<string, Record<string, Record<string, string[]>>>
}

/** 一句台詞上的卡片註記。Cards on a line. */
export interface StoryCardAnnotation {
  card_type: string
  label: string
  verb: string | null
  note_ids: number[]
}

/**
 * 一句台詞播放的一首 BGM（後端 `StoryLineBgm`）。One BGM track played during a line.
 *
 * `titles` 以語言代碼為鍵，沒有曲名的語言省略（標題畫面的曲子兩種語言都沒有，退回顯示 `code`）；
 * `code` 也是 BGM 音檔的名稱（`StoryAPI.bgmUrl`）。
 * `titles` omits languages without a title; `code` doubles as the audio name.
 */
export interface StoryLineBgm {
  code: string
  /** 同一句的第幾首（0 起算；播放中切換曲子的台詞有 0 和 1）。Order within the line. */
  ord: number
  titles: Record<string, string>
  /** EXTRA 音樂鑑賞畫面的編號；不在鑑賞畫面的是 null。Music-gallery number, if any. */
  gallery_no: number | null
}

/**
 * 一首 BGM 的循環段（後端 `StoryBgmLoop`，取自遊戲的 `<代號>.sli`）。單位是音檔的取樣點：從頭播到 `end`，
 * 之後在 `start`～`end` 之間反覆；前端讀音檔標頭的取樣率換算成秒。
 * A track's loop section in sample frames of the audio file.
 */
export interface StoryBgmLoop {
  start: number
  end: number
}

/** 流程圖可以播放的一首 BGM（後端 `StoryBgmTrack`）。A playable track. */
export interface StoryBgmTrack {
  code: string
  /** 以語言代碼為鍵；沒有曲名的曲子（例：標題畫面的曲子）是空物件。Titles; empty when untitled. */
  titles: Record<string, string>
  gallery_no: number | null
  /** 沒有 `.sli` 時為 null（整首循環）。null when the whole file loops. */
  loop: StoryBgmLoop | null
}

/**
 * 流程圖每個地方該播哪首 BGM（`GET .../bgm-map`）。Which BGM to play where.
 *
 * - `entry`：標題畫面 BGM，進遊戲頁時播。The title-screen BGM.
 * - `nodes`：每個有台詞的節點第一句的曲子；null 表示遊戲在那裡沒有 BGM（靜音）。沒有台詞的節點不列，
 *   沿用目前的曲子。Each node with lines → its opening track (null = silence).
 * - `tracks`：所有曲子（含 `entry`）。All tracks.
 */
export interface StoryBgmMap {
  build_id: number
  entry: string | null
  nodes: Record<string, string | null>
  tracks: Record<string, StoryBgmTrack>
}

/** 抽屜的一句台詞。A line. */
export interface StoryLine {
  line_id: number
  seq: number
  kind: 'line' | 'choice' | 'bgv' | string
  anchor_key: string | null
  point: number | null
  speaker: string | null
  speakers: Record<string, string>
  texts: Record<string, string>
  /** 語音檔名主幹（`game_lines.voice_file`）；旁白等沒有語音時為 null。Voice stem, or null. */
  voice: string | null
  thumb: string | null
  chapter_label: string | null
  attrs: Record<string, unknown>
  annotations: { cards?: StoryCardAnnotation[] } & Record<string, unknown>
  can_save: boolean
  /** 這句播放的 BGM，依 `ord` 排列；沒有 BGM 時是空陣列。BGM tracks in `ord` order. */
  bgm: StoryLineBgm[]
  /** BGM 的偵測方式（`A`／`實測`／`B推定`）；選項畫面等沒有時為 null。How the BGM was detected. */
  bgm_detect: string | null
  /** 這句播放中 BGM 可能切換。Whether the BGM may change during the line. */
  bgm_may_change: boolean
}

/** 一頁台詞。A page of lines. */
export interface StoryLinesPage {
  node_key: string
  build_id: number
  total: number
  offset: number
  lines: StoryLine[]
  next_annotated_seq: number | null
}

/** 台詞的位置。Where a line is. */
export interface StoryLocation {
  game_id: string
  build_id: number
  tab: string
  node_key: string
  line_id: number
  seq: number
}
