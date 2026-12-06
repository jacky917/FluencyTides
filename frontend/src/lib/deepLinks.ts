/**
 * 卡面上的 TG 深連結在網頁的處理（`docs/wip/card_face_deep_links_web_FEAT_2026-11-29.md` §7）。
 * The web side of the card faces' Telegram deep links.
 *
 * - {@link deepLinkStart}：從卡面連結的網址取出 `start` 參數（會原樣注入卡面 iframe）。
 * - {@link parseDeepLink}：把 `start` 參數拆成動作、欄位、序號、Card_ID，和後端 `DeepLinkParser` 相同
 *   （兩邊讀同一份 `shared/deep_link_cases.json` 測試）。
 * - {@link WEB_DEEP_LINK_ACTIONS}：網頁處理的動作；只有這些會在卡面被攔下，名單外的（`rec`／`recording`、`ttsaudio`、
 *   舊版 `gen_`）照舊開 TG。
 * - {@link planDeepLink}：一個連結在網頁上要做什麼（打開編輯視窗定位、執行動作、打開對話框）；只用 P2 的能力，
 *   沒有自己的業務規則。
 */

import type { GenericNoteDetail, HandlerInfo } from '../types/api'
import { fieldValues } from './cardFields'
import type { ActionConfirm, NoteFocus } from './noteActions'
import { NOT_DELETABLE, audioTargets, deleteAudioParams, deleteEntryParams, entryPreview, speakingFieldTitle } from './noteActions'

/**
 * 從卡面連結的網址取出 TG 的 `start` 參數：`https://t.me/<bot>?start=…`（也收 `telegram.me`）或
 * `tg://resolve?domain=<bot>&start=…`；其他網址回傳 null。
 * 這個函式會以 `toString()` 原樣注入卡面 iframe，必須自給自足：不能參照這個模組的其他名稱或 import，
 * 只能用 JavaScript 內建功能（`ankiFrame.test.ts` 在隔離的環境執行它）。
 * Extracts the Telegram `start` parameter from a card link, or null. Injected verbatim into the frame.
 * @param href - 連結的網址。The link URL.
 * @returns `start` 參數，或 null。The parameter, or null.
 */
export function deepLinkStart(href: unknown): string | null {
  let url
  try {
    url = new URL(String(href ?? '').trim())
  } catch {
    return null
  }
  const host = url.hostname.toLowerCase()
  const isTelegram =
    (url.protocol === 'tg:' && (host === 'resolve' || url.pathname.replace(/^\/+/, '') === 'resolve')) ||
    (/^https?:$/.test(url.protocol) && (host === 't.me' || host === 'telegram.me'))
  if (!isTelegram) return null
  const start = url.searchParams.get('start')
  return start ? start : null
}

/** 後端認得的動作前綴（和 `DeepLinkParser` 相同）。The prefixes the backend knows. */
const KNOWN_ACTIONS = [
  'rec', 'recording', 'del', 'addaudio', 'ttsaudio', 'aud', 'amenu',
  'pview', 'padd', 'pdel', 'pdone', 'pend', 'psec', 'pedit', 'pphoto', 'ptopic', 'pmask', 'pitm', 'pfld',
] as const

/** 後端認得的動作。An action the backend knows. */
export type CardAction = (typeof KNOWN_ACTIONS)[number]

const isCardAction = (value: string): value is CardAction => (KNOWN_ACTIONS as readonly string[]).includes(value)

/** 拆開的深連結：一般的 `{動作}-{欄位}-{序號}-{Card_ID}`，或舊版的 `gen_{ID}`。A parsed deep link. */
export type DeepLink =
  | { kind: 'card'; action: CardAction; field: string; index: string; cardId: string }
  | { kind: 'gen'; targetId: string }

/**
 * 拆開 `start` 參數：`{動作}-{欄位}-{序號}-{Card_ID}`（Card_ID 可以含 `-`），以及舊版的 `gen_{ID}`。
 * 格式不對或動作不認得時回傳 null（和後端 `DeepLinkParser.parse` 相同）。
 * Parses a `start` parameter like the backend's `DeepLinkParser`.
 * @param payload - `start` 參數。The parameter.
 * @returns 拆開的連結，或 null。The link, or null.
 */
export function parseDeepLink(payload: string): DeepLink | null {
  if (!payload) return null
  if (payload.startsWith('gen_')) return { kind: 'gen', targetId: payload.slice(4) }
  const parts: string[] = []
  let rest = payload
  for (let i = 0; i < 3; i += 1) {
    const cut = rest.indexOf('-')
    if (cut < 0) return null
    parts.push(rest.slice(0, cut))
    rest = rest.slice(cut + 1)
  }
  const [action, field, index] = parts
  if (!isCardAction(action)) return null
  return { kind: 'card', action, field, index, cardId: rest }
}

/**
 * 網頁處理的動作；卡面只攔這些，其他照舊開 TG、不提示。每一個在 {@link planDeepLink} 都要有對應的處理
 * （漏寫時 `planDeepLink` 的型別檢查不過）。
 * The actions the web handles; the card face intercepts only these.
 */
export const WEB_DEEP_LINK_ACTIONS = [
  'padd', 'psec', 'pitm', 'pdone', 'pend', 'pdel', 'pedit', 'pfld', 'pview', 'pphoto', 'ptopic', 'pmask', 'del', 'addaudio',
  'ttsaudio', 'aud', 'amenu',
] as const satisfies readonly CardAction[]

/** 網頁處理的動作。An action the web handles. */
export type WebDeepLinkAction = (typeof WEB_DEEP_LINK_ACTIONS)[number]

const isWebAction = (action: CardAction): action is WebDeepLinkAction =>
  (WEB_DEEP_LINK_ACTIONS as readonly string[]).includes(action)

/** 一次具名動作（交給 `useNoteAction`）。A named action to run. */
export interface PlannedAction {
  action: string
  params: Record<string, unknown>
  label: string
  success?: string
  /** 有給時先請使用者確認。Asks the user first when given. */
  confirm?: ActionConfirm
}

/** 一個深連結在網頁上要做的事。What the web does for a deep link. */
export type DeepLinkPlan =
  | { kind: 'fields'; focus: NoteFocus | null }
  | { kind: 'choose-field'; title: string; fields: string[] }
  | { kind: 'run'; request: PlannedAction }
  | { kind: 'add-audio'; initialTarget: string }
  | { kind: 'tts-audio'; field: string; index: string }
  | { kind: 'audio-menu'; menu: AudioMenu }
  | { kind: 'topics' }
  | { kind: 'error'; message: string }

/** 「⋯」選單的一段語音：按鈕文字，以及刪掉它的動作（先確認）。A clip of the more menu. */
export interface AudioMenuClip {
  label: string
  request: PlannedAction & { confirm: ActionConfirm }
}

/**
 * 卡面頭像列的「⋯」選單（`amenu`）：上傳語音、刪除語音，和 TG 的「⋯」選單相同。
 * The more menu of an avatar row: upload a clip, delete a clip.
 */
export interface AudioMenu {
  /** 標題：欄位。The heading: the field. */
  title: string
  /** 參考回答的欄位是那筆回答，其他是 null。The answer, for a reference field. */
  subtitle: string | null
  /** 加音檔對話框預選的位置（`audioTargets` 的 key）；不能上傳時是 null。Where an upload goes, or null. */
  upload: string | null
  /** 這一列的語音。The row's clips. */
  clips: AudioMenuClip[]
}

/** {@link planDeepLink} 需要的資料。What {@link planDeepLink} needs. */
export interface DeepLinkContext {
  /** 目前顯示的筆記（含 Card_ID 與 JSON 欄位）。The note on screen. */
  note: GenericNoteDetail
  /** 筆記的 handler（呼叫端先確認讀得到）。The note's handler. */
  handler: HandlerInfo
}

/** 卡面可能過時：連結和目前資料對不上時的說明。When the link does not match the data. */
const STALE = '這個按鈕對不上目前的資料（卡面可能還沒更新），請重新整理卡片後再試。'

/** 在網頁上沒有作用的連結。A link the web does nothing with. */
const NO_EFFECT = '這個連結在網頁上沒有作用。'

/** 欄位壞掉時的說明（不是卡面過時，要在 Anki 修正）。When the field cannot be read. */
const broken = (field: string, error: string) => `${speakingFieldTitle(field)}的資料格式壞了：${error}（請在 Anki 修正這個欄位）`

/**
 * 拆開人脈卡清單連結的序號：`{序號}_{指紋}`。
 * Splits a person list link's `{index}_{fingerprint}`.
 * @param raw - 序號部分。The index part.
 * @returns 序號與指紋，或 null。The index and fingerprint, or null.
 */
export function parseItemRef(raw: string): { index: number; fingerprint: string } | null {
  const match = /^(\d+)_(\w+)$/.exec(raw)
  return match ? { index: Number(match[1]), fingerprint: match[2] } : null
}

/**
 * 一個深連結在網頁上要做什麼（實際的對照見計畫書 §12 P3 的表），和 TG 收到同一個連結時的處理相同：
 * - `padd`：在那一欄新增一筆；`psec`：區塊只有一欄時直接定位（清單新增一筆、文字欄位放上游標），多欄時先選；
 *   `pview`：打開編輯視窗；`pedit`、`pfld`、`pphoto`：定位到那一欄（欄位旁有卡面隱藏開關，照片欄可以換照片）。
 * - `pitm`：定位到那一筆並打開它的選單；`pdel`：刪除（先確認）；`pdone`：標成完成（先確認）；
 *   `pend`：劃掉（直接做，可以取消劃掉）；`pmask`：切換內文遮名字；`ptopic`：AI 分析與話題。
 * - `del`：刪掉口說卡的一筆（先確認，帶上看到的那一筆）；`addaudio`：加音檔對話框，預選那個位置。
 * - `ttsaudio`：AI 語音對話框（選角色、生成、試聽、存進卡片）。
 * - `aud`：舊卡面的長按語音頭像，刪掉那段語音（先確認，帶上看到的那段）；參考回答的位置是 `{回答}_{語音}`。
 * - `amenu`：頭像列的「⋯」，打開語音選單（上傳、刪除）；參考回答的位置是回答，音檔清單是 `none`。
 * Card_ID 對不上目前的筆記、欄位壞掉時是錯誤（這時已經攔下，不會再開 TG）。
 * Plans what the web does for a deep link, the same as TG does.
 * @param link - 拆開的連結。The link.
 * @param context - 目前的筆記與 handler。The note and handler.
 * @returns 要做的事。The plan.
 */
export function planDeepLink(link: DeepLink, context: DeepLinkContext): DeepLinkPlan {
  if (link.kind === 'gen' || !isWebAction(link.action)) return { kind: 'error', message: NO_EFFECT }
  const { note, handler } = context
  const cardId = (fieldValues(note).Card_ID ?? '').trim()
  if (!cardId || cardId !== link.cardId) {
    return { kind: 'error', message: '這個按鈕不是這張卡片的（Card_ID 對不上），請重新整理卡片後再試。' }
  }
  const { action, field, index } = link
  const noteId = note.note_id
  const lists = note.json_fields ?? {}
  const hasField = (name: string) => note.fields.some((f) => f.name === name)

  switch (action) {
    case 'pview':
      return { kind: 'fields', focus: null }
    case 'padd':
      return hasField(field) ? { kind: 'fields', focus: { noteId, field, add: true } } : { kind: 'error', message: STALE }
    case 'psec': {
      const fields = (handler.card_sections?.[field] ?? []).filter(hasField)
      if (fields.length === 0) return { kind: 'error', message: STALE }
      if (fields.length === 1) return { kind: 'fields', focus: sectionFocus(note, fields[0]) }
      return { kind: 'choose-field', title: '要新增哪一項？', fields }
    }
    case 'pedit':
    case 'pfld':
    case 'pphoto':
      return hasField(field) ? { kind: 'fields', focus: { noteId, field } } : { kind: 'error', message: STALE }
    case 'pitm':
    case 'pdel':
    case 'pdone':
    case 'pend': {
      const ref = parseItemRef(index)
      const state = lists[field]
      if (!ref || !state) return { kind: 'error', message: STALE }
      if (state.error !== null) return { kind: 'error', message: broken(field, state.error) }
      if (action === 'pitm') return { kind: 'fields', focus: { noteId, field, ...ref, menu: true } }
      if (action === 'pdel') {
        return { kind: 'run', request: {
          action: 'remove_item', params: { field, ...ref }, label: '刪除', success: '已刪除這一筆',
          confirm: { title: '刪除這一筆', message: '確定要刪除這一筆嗎？此操作無法復原。', confirmLabel: '刪除', destructive: true },
        } }
      }
      if (action === 'pdone') {
        return { kind: 'run', request: {
          action: 'set_followup_status', params: { ...ref, status: 'done' }, label: '標成完成',
          confirm: { title: '標成完成', message: '確定這一筆待追蹤已經完成了嗎？', confirmLabel: '標成完成' },
        } }
      }
      return { kind: 'run', request: {
        action: 'set_history_status', params: { field, ...ref, ended: true },
        label: field === 'Company' ? '標成離職' : '劃掉', success: field === 'Company' ? '已標成離職' : '已劃掉',
      } }
    }
    case 'pmask': {
      // 連結的序號是切換後的狀態：on＝遮名字（和 TG 相同）
      if (index !== 'on' && index !== 'off') return { kind: 'error', message: STALE }
      const masked = index === 'on'
      return { kind: 'run', request: {
        action: 'set_toggle', params: { name: 'text_unmasked', field: null, on: !masked },
        label: masked ? '改成內文遮名字' : '改成內文不遮名字',
        success: masked ? '已改成：送給 AI 的內文遮名字（下次分析時生效）' : '已改成：送給 AI 的內文不遮名字（下次分析時生效）',
      } }
    }
    case 'ptopic':
      return { kind: 'topics' }
    case 'del': {
      const state = lists[field]
      if (state && state.error !== null) return { kind: 'error', message: broken(field, state.error) }
      if (!state || state.items.length === 0) return { kind: 'error', message: `${speakingFieldTitle(field)}已經沒有資料。` }
      const position = index === 'last' ? state.items.length - 1 : /^\d+$/.test(index) ? Number(index) : -1
      const item = state.items[position]
      if (item === undefined) return { kind: 'error', message: '這筆資料已不存在（卡面可能還沒更新），請重新整理卡片後再試。' }
      if (!item || typeof item !== 'object' || Array.isArray(item)) return { kind: 'error', message: NOT_DELETABLE }
      return { kind: 'run', request: {
        action: 'delete_entry', params: deleteEntryParams(field, position, item as Record<string, unknown>), label: '刪除',
        success: `已刪除${speakingFieldTitle(field)}的一筆`,
        confirm: {
          title: `刪除${speakingFieldTitle(field)}`, message: `確定要刪除這一筆嗎？此操作無法復原。\n${entryPreview(item)}`,
          confirmLabel: '刪除', destructive: true,
        },
      } }
    }
    case 'addaudio': {
      const state = lists[field]
      if (state && state.error !== null) return { kind: 'error', message: broken(field, state.error) }
      // 卡面的正面語音連結用 `none`（後端視同加在最後），`audioTargets` 的位置叫 `last`
      const slot = index === 'none' ? 'last' : index
      const target = audioTargets(handler, note).find((t) => t.field_name === field && t.index === slot)
      return target ? { kind: 'add-audio', initialTarget: target.key } : { kind: 'error', message: STALE }
    }
    case 'ttsaudio': {
      // 要念什麼、能不能念由後端決定（GET …/tts），這裡只擋欄位不在、清單壞掉的情況
      const state = lists[field]
      if (state && state.error !== null) return { kind: 'error', message: broken(field, state.error) }
      return hasField(field) ? { kind: 'tts-audio', field, index } : { kind: 'error', message: STALE }
    }
    case 'aud':
      return planDeleteAudio(lists, field, index)
    case 'amenu':
      return planAudioMenu(context, field, index)
    default: {
      // 名單內的動作都要有處理：漏寫時這裡的型別檢查不過
      const unhandled: never = action
      return { kind: 'error', message: `${NO_EFFECT}（${String(unhandled)}）` }
    }
  }
}

/** 欄位的語音放在參考回答裡（`References`、`References_XX`），和後端 `audio_actions.in_references` 相同。 */
const inReferences = (field: string) => field === 'References' || field.startsWith('References_')

/** 是不是一般的物件（不是陣列、不是 null）。Whether a value is a plain object. */
const isRecord = (value: unknown): value is Record<string, unknown> =>
  Boolean(value) && typeof value === 'object' && !Array.isArray(value)

/**
 * `aud`（長按卡面語音頭像）：找出那段語音，確認後以 `delete_audio` 刪掉（和 TG 的語音選單相同）。
 * Plans deleting the clip a long-pressed avatar points at.
 * @param lists - 筆記的 JSON 欄位。The note's JSON fields.
 * @param field - 欄位。The field.
 * @param index - 連結上的位置：`k`，參考回答的欄位是 `{回答}_{語音}`。The position on the link.
 * @returns 要做的事。The plan.
 */
function planDeleteAudio(lists: NonNullable<GenericNoteDetail['json_fields']>, field: string, index: string): DeepLinkPlan {
  const title = speakingFieldTitle(field)
  const match = inReferences(field) ? /^(\d+)_(\d+)$/.exec(index) : /^(\d+)$/.exec(index)
  const state = lists[field]
  if (!match || !state) return { kind: 'error', message: STALE }
  if (state.error !== null) return { kind: 'error', message: broken(field, state.error) }
  const position = Number(match[1])
  const audioIndex = match[2] === undefined ? null : Number(match[2])
  const holder = state.items[position]
  const clip = audioIndex === null ? holder : isRecord(holder) && Array.isArray(holder.audios) ? holder.audios[audioIndex] : undefined
  if (!isRecord(clip)) return { kind: 'error', message: '這段語音已經不在了（卡面可能還沒更新），請重新整理卡片後再試。' }
  const speaker = typeof clip.speaker === 'string' && clip.speaker ? clip.speaker : '（未填）'
  const answer = audioIndex !== null && isRecord(holder) && typeof holder.content === 'string' ? `\n回答：${holder.content}` : ''
  return { kind: 'run', request: {
    action: 'delete_audio', params: deleteAudioParams(field, position, audioIndex, clip), label: '刪除語音',
    success: `已刪除${title}的語音（${speaker}）`,
    confirm: {
      title: `刪除${title}的語音`, message: `確定要刪除這段語音嗎？此操作無法復原。\n說話者：${speaker}${answer}`,
      confirmLabel: '刪除', destructive: true,
    },
  } }
}

/**
 * `amenu`（頭像列的「⋯」）：這一列能不能上傳、有哪些語音可以刪（和 TG 的「⋯」選單相同）。
 * 參考回答的欄位位置是回答的序號，音檔清單（`Prompt_Audios` 等）是 `none`。
 * Plans the more menu of an avatar row.
 * @param context - 目前的筆記與 handler。The note and handler.
 * @param field - 欄位。The field.
 * @param index - 連結上的位置。The position on the link.
 * @returns 要做的事。The plan.
 */
function planAudioMenu({ note, handler }: DeepLinkContext, field: string, index: string): DeepLinkPlan {
  const lists = note.json_fields ?? {}
  const references = inReferences(field)
  const fits = references ? /^\d+$/.test(index) : index === 'none'
  const state = lists[field]
  if (!fits || !state) return { kind: 'error', message: STALE }
  if (state.error !== null) return { kind: 'error', message: broken(field, state.error) }
  const position = references ? Number(index) : null
  const holder = position === null ? null : state.items[position]
  if (position !== null && !isRecord(holder)) {
    return { kind: 'error', message: '這筆回答已經不在了（卡面可能還沒更新），請重新整理卡片後再試。' }
  }
  const clipList: unknown[] = !isRecord(holder) ? state.items : Array.isArray(holder.audios) ? holder.audios : []
  const clips: AudioMenuClip[] = []
  clipList.forEach((clip, j) => {
    if (!isRecord(clip)) return
    const plan = planDeleteAudio(lists, field, position === null ? String(j) : `${position}_${j}`)
    if (plan.kind !== 'run' || !plan.request.confirm) return
    const speaker = typeof clip.speaker === 'string' && clip.speaker ? clip.speaker : '（未填）'
    clips.push({ label: `${j + 1}. ${speaker}`, request: { ...plan.request, confirm: plan.request.confirm } })
  })
  // 卡面的音檔清單連結用 `none`，`audioTargets` 的位置叫 `last`（和 addaudio 相同）
  const slot = position === null ? 'last' : String(position)
  const upload = audioTargets(handler, note).find((t) => t.field_name === field && t.index === slot)?.key ?? null
  if (upload === null && clips.length === 0) return { kind: 'error', message: STALE }
  const content = isRecord(holder) && typeof holder.content === 'string' ? holder.content : ''
  return { kind: 'audio-menu', menu: {
    title: `${speakingFieldTitle(field)}的語音`,
    subtitle: position === null ? null : `回答 ${position + 1}：${content}`,
    upload,
    clips,
  } }
}

/**
 * 從區塊選了一欄之後要定位到哪裡：清單是新增一筆，文字欄位是放上游標修改（和 TG 的「改資料」相同）。
 * Where to go after picking a field of a section: add to a list, or edit a text field.
 * @param note - 筆記。The note.
 * @param field - 欄位。The field.
 * @returns 定位。The focus.
 */
export function sectionFocus(note: GenericNoteDetail, field: string): NoteFocus {
  return note.json_fields?.[field] ? { noteId: note.note_id, field, add: true } : { noteId: note.note_id, field }
}
