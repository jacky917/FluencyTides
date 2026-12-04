/**
 * 卡片的具名動作在網頁上的規則（`docs/wip/card_face_deep_links_web_FEAT_2026-11-29.md` §6.2）。
 * The web-side rules for a card's named actions.
 *
 * 動作本身的規則（欄位白名單、序號與指紋的比對、寫入後同步）都在後端；這裡只決定網頁顯示什麼：
 * - 定位：卡面連結帶的序號＋指紋對到清單的哪一筆（和後端 `resolve_index` 相同的判斷，指紋由後端算好）。
 * - 人脈卡一筆的選單：和 TG 長按一筆的選單相同（隱藏／顯示、劃掉／離職、標成完成、目標的狀態、修改、刪除）。
 * - 口說卡：能加音檔的位置、能刪的清單（欄位從 `GET /handlers` 的 `action_schemas` 讀，不自己寫一份）。
 * - AI 話題的分析段落。
 * The backend owns the rules; this module only decides what the page shows.
 */

import type { CardToggleState, GenericNoteDetail, HandlerInfo, JsonFieldSpec, JsonFieldState, PersonInsight } from '../types/api'

/** 清單的 item schema 有這個鍵（失效日）時，選單才有劃掉／離職。The item key that makes a list strikable. */
const ENDED_KEY = 'ended'

/**
 * 動作某個參數的可選值（`action_schemas` 裡的 `enum`）；沒有這個動作或參數時為空。
 * The allowed values of an action's parameter, or empty.
 * @param handler - handler 資訊。The handler.
 * @param action - 動作名稱。The action.
 * @param param - 參數名稱。The parameter.
 * @returns 可選值。The values.
 */
export function actionChoices(handler: HandlerInfo | undefined, action: string, param: string): string[] {
  const schema = handler?.action_schemas?.[action] as { properties?: Record<string, { enum?: unknown[] }> } | undefined
  const property = schema?.properties?.[param]
  const values = property?.enum
  if (property && !Array.isArray(values)) {
    // 動作與參數都在，卻讀不到可選值：後端 schema 的形狀變了（例如變成 anyOf），用到它的按鈕會整塊消失
    console.error(`[noteActions] ${handler?.name}.${action} 的 ${param} 沒有 enum`, property)
  }
  return Array.isArray(values) ? values.filter((value): value is string => typeof value === 'string') : []
}

/**
 * 網頁能不能呼叫這個動作（`action_schemas` 有列）。
 * Whether the web may call the action.
 * @param handler - handler 資訊。The handler.
 * @param action - 動作名稱。The action.
 * @returns 能呼叫時為 true。True when available.
 */
export function canRunAction(handler: HandlerInfo | undefined, action: string): boolean {
  return Boolean(handler?.action_schemas && action in handler.action_schemas)
}

// ============================================================================
// 定位（F2）
// ============================================================================

/**
 * 編輯視窗要定位到的地方：哪一張筆記的哪一欄，以及（清單時）哪一筆或要不要新增一筆。
 * Where the fields dialog should take the user.
 */
export interface NoteFocus {
  /** 這個定位屬於哪一張筆記；編輯視窗顯示的不是它時不定位。The note the focus belongs to. */
  noteId: number
  /** 欄位名稱。The field. */
  field: string
  /** 卡面上的序號（可能過時）。The index on the card face. */
  index?: number
  /** 那一筆的指紋；有給時以它確認是同一筆。That item's fingerprint. */
  fingerprint?: string
  /** 打開時在這一欄新增一筆。Adds a new item to the field. */
  add?: boolean
  /** 打開那一筆的選單（卡面的長按一筆）。Opens the item's menu. */
  menu?: boolean
}

/** 一個 JSON 欄位在編輯視窗裡的區塊 id（定位用）。The section id of a JSON field. */
export const jsonSectionId = (field: string) => `json-${encodeURIComponent(field)}`

/** 口說卡一個清單在編輯視窗裡的區塊 id（定位用）。The section id of a speaking list. */
export const speakingSectionId = (field: string) => `speaking-${encodeURIComponent(field)}`

/**
 * 找出卡面連結指的那一筆：序號上的那筆指紋相符就用它，否則清單裡同指紋的唯一一筆（和後端 `resolve_index` 相同）。
 * Finds the item a card link points at, like the backend's `resolve_index`.
 * @param state - 這一欄目前的內容。The field's content.
 * @param index - 卡面上的序號。The index on the card.
 * @param fingerprint - 那一筆的指紋；省略時只看序號。The fingerprint.
 * @returns 目前清單中的序號；找不到同一筆時為 null。The current index, or null.
 */
export function locateItem(state: JsonFieldState, index: number | undefined, fingerprint?: string): number | null {
  const count = state.items.length
  const inRange = index !== undefined && index >= 0 && index < count
  if (fingerprint === undefined) return inRange ? index : null
  if (inRange && state.fingerprints[index] === fingerprint) return index
  const matches = state.fingerprints.flatMap((value, i) => (value === fingerprint ? [i] : []))
  return matches.length === 1 ? matches[0] : null
}

/**
 * 找出某個卡面開關的狀態。
 * Finds a card-face switch.
 * @param note - 筆記。The note.
 * @param name - 開關的鍵。The switch key.
 * @param field - 欄位；整張筆記一個開關時省略。The field.
 * @returns 開關；這張筆記沒有這個開關時為 undefined。The switch, or undefined.
 */
export function findToggle(note: GenericNoteDetail | null | undefined, name: string, field: string | null = null) {
  return note?.toggles?.find((toggle: CardToggleState) => toggle.name === name && toggle.field === field)
}

// ============================================================================
// 人脈卡一筆的選單（F3）
// ============================================================================

/** 確認視窗的內容。A confirmation. */
export interface ActionConfirm {
  title: string
  message: string
  confirmLabel: string
  destructive?: boolean
}

/**
 * 選單的一項：執行一個具名動作、（`edit`）跳到那一筆的表單（`focus` 是要聚焦的鍵，「改時間」用），
 * 或（`reorder`）進入那個清單的排序模式。
 * One menu entry: a named action, jumping to the item's form, or entering reorder mode.
 */
export type ItemMenuEntry =
  | { kind: 'action'; key: string; label: string; action: string; params: Record<string, unknown>; confirm?: ActionConfirm }
  | { kind: 'edit'; key: string; label: string; focus?: string }
  | { kind: 'reorder'; key: string; label: string }

/** 選單需要知道的那一筆。The item the menu is for. */
export interface MenuItem {
  field: string
  /** 清單的標題（例如「待追蹤」）。The list's title. */
  title: string
  index: number
  fingerprint: string
  item: unknown
  /** 那一筆的摘要（確認訊息用）。A short summary, for confirmations. */
  summary: string
  /** 能不能調整這一筆的順序（清單分段排序、它屬於兩筆以上的一段）。Whether the item can be reordered. */
  reorderable?: boolean
}

/**
 * 人脈卡一筆的選單，和 TG 長按一筆的選單相同：在卡面隱藏／顯示、劃掉／取消劃掉（職位是離職／恢復現職）、
 * 待追蹤的標成完成／改回進行中、目標的達成／放棄／重開、修改、改時間（清單有時間欄位時）、調整順序（能排序時，
 * TG 是上移、下移）、刪除。只列出 handler 開放的動作；刪除與標成完成先確認，劃掉直接做（計畫書 §11 Q3）。
 * 「改時間」「調整順序」見 person_list_reorder 計畫書 D6、D8。
 * The person card's per-item menu, the same as TG's long-press menu.
 * @param target - 那一筆。The item.
 * @param spec - 清單的格式（看有沒有失效日、時間欄位）。The list's format.
 * @param available - 網頁能不能呼叫某個動作。Whether an action is available.
 * @returns 選單項目。The entries.
 */
export function personItemMenu(
  target: MenuItem,
  spec: JsonFieldSpec,
  available: (action: string) => boolean,
): ItemMenuEntry[] {
  const { field, index, fingerprint, item } = target
  const ref = { field, index, fingerprint }
  // 待追蹤、目標各只有一個清單，它們的動作不帶 field
  const listRef = { index, fingerprint }
  const record = item && typeof item === 'object' && !Array.isArray(item) ? (item as Record<string, unknown>) : null
  const entries: ItemMenuEntry[] = []
  const add = (entry: ItemMenuEntry) => {
    if (entry.kind !== 'action' || available(entry.action)) entries.push(entry)
  }
  if (record) {
    const hidden = record.hidden === true
    add({ kind: 'action', key: 'hidden', label: hidden ? '在卡面顯示' : '在卡面隱藏', action: 'set_hidden',
      params: { ...ref, hidden: !hidden } })
    const properties = (spec.item_schema as { properties?: Record<string, unknown> }).properties ?? {}
    if (ENDED_KEY in properties) {
      const active = !String(record.ended ?? '').trim()
      const label = field === 'Company' ? (active ? '離職' : '恢復現職') : active ? '劃掉' : '取消劃掉'
      add({ kind: 'action', key: 'ended', label, action: 'set_history_status', params: { ...ref, ended: active } })
    }
    if (field === 'Followups_JSON') {
      const done = record.status === 'done'
      add(done
        ? { kind: 'action', key: 'status', label: '改回進行中', action: 'set_followup_status', params: { ...listRef, status: 'open' } }
        : { kind: 'action', key: 'status', label: '標成完成', action: 'set_followup_status', params: { ...listRef, status: 'done' },
            confirm: { title: '標成完成', message: `確定這一筆已經完成了嗎？\n${target.summary}`, confirmLabel: '標成完成' } })
    }
    if (field === 'Goals_JSON') {
      const goalAction = (key: string, label: string, status: string): ItemMenuEntry =>
        ({ kind: 'action', key, label, action: 'set_goal_status', params: { ...listRef, status } })
      if (String(record.status ?? 'open') === 'open') {
        add(goalAction('done', '達成', 'done'))
        add(goalAction('dropped', '放棄', 'dropped'))
      } else {
        add(goalAction('open', '重開', 'open'))
      }
    }
    add({ kind: 'edit', key: 'edit', label: '修改' })
    const timeKey = spec.time_keys?.[0]
    if (timeKey) add({ kind: 'edit', key: 'edit_time', label: '改時間', focus: timeKey })
    if (target.reorderable && available('move_item')) add({ kind: 'reorder', key: 'reorder', label: '調整順序' })
  }
  add({ kind: 'action', key: 'remove', label: '刪除', action: 'remove_item', params: ref,
    confirm: { title: `刪除${target.title}`, message: `確定要刪除這一筆嗎？此操作無法復原。\n${target.summary}`,
      confirmLabel: '刪除', destructive: true } })
  return entries
}

// ============================================================================
// 口說卡：加音檔與刪一筆（F5、F6）
// ============================================================================

/** 口說卡 JSON 欄位的中文名稱（和後端 `speaking_actions.FIELD_TITLES` 相同，改時一起改）。Field titles. */
const FIELD_TITLES: Record<string, string> = {
  References: '參考範本', Recordings: '歷史錄音', Prompt_Audios: '正面語音',
  // 表達卡的音檔清單（和後端 `audio_actions._AUDIO_FIELD_TITLES` 相同）
  Answer_Audios: '改寫後說法的語音', Phrase_Audios: '目標片語的語音',
}

/** 三語卡的語言碼與顯示名。The trilingual languages. */
const LANGS: Record<string, string> = { ZH: '中', JA: '日', EN: '英' }

/** 三語卡的 handler：`Prompt_Audios` 每個語言一條，位置是語言碼。The trilingual handler. */
const TRILINGUAL_HANDLER = 'speaking_trilingual'

/**
 * 口說卡 JSON 欄位的中文名稱；三語卡的欄位帶語言（例如「參考範本（日）」）。
 * The Chinese name of a speaking card's JSON field.
 * @param field - 欄位名稱。The field.
 * @returns 名稱；不認得的欄位原樣回傳。The title.
 */
export function speakingFieldTitle(field: string): string {
  const match = /^(.*)_(ZH|JA|EN)$/.exec(field)
  if (match) return `${FIELD_TITLES[match[1]] ?? match[1]}（${LANGS[match[2]]}）`
  return FIELD_TITLES[field] ?? field
}

/**
 * 一筆的文字：內容，沒有就日期，再沒有就整筆。和後端 `entry_preview` 大致相同，只是 `content` 為 null 時這裡改用日期、
 * 整筆用 JSON 表示（只影響顯示）。An entry's text.
 */
export function entryPreview(item: unknown): string {
  if (item && typeof item === 'object' && !Array.isArray(item)) {
    const record = item as Record<string, unknown>
    const text = record.content ?? record.date
    return text === undefined || text === null ? JSON.stringify(record) : String(text)
  }
  return String(item)
}

/** 加音檔的一個位置。A place an audio clip can go. */
export interface AudioTarget {
  key: string
  label: string
  field_name: string
  /** 位置：數字、`last`，三語卡的正面語音是語言碼。The slot. */
  index: string
}

/**
 * 加音檔位置的鍵：`{欄位}:{位置}`。The key of an audio target.
 * @param field - 欄位。The field.
 * @param index - 位置（數字、`last` 或語言碼）。The slot.
 * @returns 鍵。The key.
 */
export const audioTargetKey = (field: string, index: string | number) => `${field}:${index}`

/**
 * `add_audio` 的參數。The parameters of `add_audio`.
 * @param target - 位置。The target.
 * @param clip - 上傳好的音檔、說話者、頭像檔名（不用頭像時為空字串）。The clip.
 * @returns 參數。The parameters.
 */
export function addAudioParams(target: AudioTarget, clip: { audio: string; speaker: string; avatar: string }): Record<string, unknown> {
  return { field_name: target.field_name, index: target.index, audio: clip.audio, speaker: clip.speaker.trim(), avatar: clip.avatar }
}

/**
 * 這張口說卡能加音檔的位置：正面語音（三語卡每個語言一條，會覆蓋）與每一筆參考範本。
 * Where audio can be added on a speaking card.
 * @param handler - handler 資訊（`add_audio` 的欄位從 `action_schemas` 讀）。The handler.
 * @param note - 筆記（參考範本的清單）。The note.
 * @returns 位置；不開放加音檔時為空。The targets.
 */
export function audioTargets(handler: HandlerInfo | undefined, note: GenericNoteDetail | null | undefined): AudioTarget[] {
  if (!handler || !note) return []
  const targets: AudioTarget[] = []
  for (const field of actionChoices(handler, 'add_audio', 'field_name')) {
    if (field === 'Prompt_Audios') {
      if (handler.name === TRILINGUAL_HANDLER) {
        for (const [code, name] of Object.entries(LANGS)) {
          targets.push({ key: audioTargetKey(field, code), label: `正面語音（${name}，會換掉原本的）`, field_name: field, index: code })
        }
      } else {
        targets.push({ key: audioTargetKey(field, 'last'), label: '正面語音（加在最後）', field_name: field, index: 'last' })
      }
    } else if (field.startsWith('References')) {
      const items = note.json_fields?.[field]?.items ?? []
      items.forEach((item, i) => {
        targets.push({
          key: audioTargetKey(field, i),
          label: `${speakingFieldTitle(field)} ${i + 1}：${entryPreview(item).slice(0, 40)}`,
          field_name: field,
          index: String(i),
        })
      })
    }
  }
  return targets
}

/** 清單的一筆（刪除用）。An entry of a deletable list. */
export interface DeletableEntry {
  index: number
  label: string
  /**
   * 刪除時送回的那一筆（序號位移時後端不刪；網頁刪除一定要帶）。不是物件的舊資料為 null：網頁不能刪，要在 Anki 修正。
   * The entry as seen; null when it is not an object, which the web cannot delete.
   */
  expected: Record<string, unknown> | null
}

/** 不是物件的一筆不能在網頁刪的原因。Why a non-object entry cannot be deleted here. */
export const NOT_DELETABLE = '這一筆的格式不是物件，網頁不能刪，請在 Anki 修正這個欄位。'

/**
 * `delete_entry` 的參數：帶上看到的那一筆，別處改過、序號位移時後端不刪。
 * The parameters of `delete_entry`, with the entry as seen.
 * @param field - 欄位。The field.
 * @param index - 序號。The index.
 * @param expected - 看到的那一筆。The entry as seen.
 * @returns 參數。The parameters.
 */
export function deleteEntryParams(field: string, index: number, expected: Record<string, unknown>): Record<string, unknown> {
  return { field_name: field, index, expected }
}

/**
 * `delete_audio` 的參數：刪掉一段語音，帶上看到的那段（後端在位置上那段已經不是它時不刪）。
 * The parameters of `delete_audio`, with the clip as seen.
 * @param field - 欄位。The field.
 * @param index - 音檔清單裡的位置；參考回答的欄位是第幾筆回答。The clip's or the answer's position.
 * @param audioIndex - 參考回答的欄位才有：那筆回答的第幾段語音。The clip's position in the answer, or null.
 * @param expected - 看到的那段語音。The clip as seen.
 * @returns 參數。The parameters.
 */
export function deleteAudioParams(
  field: string, index: number, audioIndex: number | null, expected: Record<string, unknown>,
): Record<string, unknown> {
  return { field_name: field, index, audio_index: audioIndex, expected }
}

/**
 * `set_toggle` 的參數：把卡面開關切到另一邊。The parameters of `set_toggle`, flipping the switch.
 * @param toggle - 開關目前的狀態。The switch.
 * @returns 參數。The parameters.
 */
export function toggleParams(toggle: CardToggleState): Record<string, unknown> {
  return { name: toggle.name, field: toggle.field, on: !toggle.on }
}

/** 一欄能刪的清單。A list whose entries can be deleted. */
export interface EntryGroup {
  field: string
  title: string
  entries: DeletableEntry[]
  /** 欄位壞掉時的原因（這時不能刪）。Why the field is unreadable. */
  error: string | null
}

/**
 * 這張口說卡能刪的清單與每一筆（欄位從 `action_schemas` 的 `delete_entry` 讀）。
 * The lists of a speaking card whose entries can be deleted.
 * @param handler - handler 資訊。The handler.
 * @param note - 筆記。The note.
 * @returns 每一欄的清單；空清單也列（`entries` 為空），這張筆記沒有的欄位不列。The lists, empty ones included.
 */
export function deletableEntries(handler: HandlerInfo | undefined, note: GenericNoteDetail | null | undefined): EntryGroup[] {
  if (!handler || !note) return []
  return actionChoices(handler, 'delete_entry', 'field_name').flatMap((field) => {
    const state = note.json_fields?.[field]
    if (!state) return []
    const entries = state.items.map((item, index) => {
      const record = item && typeof item === 'object' && !Array.isArray(item) ? (item as Record<string, unknown>) : null
      const score = record && typeof record.score === 'number' ? `（${record.score} 分）` : ''
      const audios = record && Array.isArray(record.audios) && record.audios.length > 0 ? `（${record.audios.length} 個音檔）` : ''
      return { index, label: `${entryPreview(item).slice(0, 60)}${score}${audios}`, expected: record }
    })
    return [{ field, title: speakingFieldTitle(field), entries, error: state.error }]
  })
}

// ============================================================================
// AI 話題（F7）
// ============================================================================

/**
 * 分析的段落（和 TG 的回覆相同的標題；空的不列）。
 * The insight's sections, titled as TG shows them; empty ones are left out.
 * @param insight - 分析。The insight.
 * @returns 段落。The sections.
 */
export function insightSections(insight: PersonInsight): { label: string; text: string }[] {
  const sections = [
    { label: '在意的事', text: insight.values },
    { label: '相處方式', text: insight.communication },
    { label: '最近', text: insight.current_state },
    { label: '留意', text: insight.cautions },
  ]
  return sections.filter((section) => section.text.trim())
}
