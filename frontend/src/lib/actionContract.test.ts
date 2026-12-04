import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { parseDeepLink, planDeepLink } from './deepLinks'
import { moveItemParams } from './listReorder'
import {
  addAudioParams,
  deleteEntryParams,
  personItemMenu,
  toggleParams,
  type AudioTarget,
  type ItemMenuEntry,
  type MenuItem,
} from './noteActions'
import type { GenericNoteDetail, HandlerInfo, JsonFieldSpec } from '../types/api'

/**
 * 網頁送出的具名動作參數（後端 tests/test_web_action_contract.py 用 ACTION_PARAMS 驗證同一份）。
 * The web's action requests, which the backend validates against its models.
 */
interface ActionRequest {
  handler: string
  action: string
  params: Record<string, unknown>
}
const CONTRACT = JSON.parse(
  readFileSync(new URL('../../../shared/web_action_requests.json', import.meta.url), 'utf-8'),
) as { requests: Record<string, ActionRequest> }

const PERSON = 'person_profile'
const COACH = 'speaking_coach'

/** 選單裡某一項送出的請求。The request a menu entry sends. */
function menuRequest(entries: ItemMenuEntry[], label: string): ActionRequest {
  const entry = entries.find((e) => e.label === label)
  if (entry?.kind !== 'action') throw new Error(`選單沒有「${label}」`)
  return { handler: PERSON, action: entry.action, params: entry.params }
}

/** 一個深連結要執行的請求。The request a deep link runs. */
function linkRequest(payload: string, note: GenericNoteDetail, handler: HandlerInfo): ActionRequest {
  const plan = planDeepLink(parseDeepLink(payload)!, { note, handler })
  if (plan.kind !== 'run') throw new Error(`${payload} 沒有執行動作：${JSON.stringify(plan)}`)
  return { handler: handler.name, action: plan.request.action, params: plan.request.params }
}

function handlerInfo(name: string, extra: Partial<HandlerInfo> = {}): HandlerInfo {
  const open = { supported: true, reason: null }
  return {
    name,
    title: name,
    note_types: [],
    capabilities: {
      create: { supported: false, reason: '—', channels: [], flow: null, deck: null, fixed_deck: null, note_type: null },
      read: open,
      update_fields: open,
      delete: open,
      actions: [],
      graph: { supported: false, reason: '—', links: false },
    },
    create_schema: null,
    json_fields: [],
    media_fields: {},
    ...extra,
  }
}

function noteOf(cardId: string, jsonFields: GenericNoteDetail['json_fields']): GenericNoteDetail {
  return {
    note_id: 5,
    note_type: 'X',
    tags: [],
    cards: [],
    fields: [{ name: 'Card_ID', value: cardId }, ...Object.keys(jsonFields ?? {}).map((name) => ({ name, value: '[]' }))],
    handler: 'x',
    permissions: {
      update_fields: { allowed: true, reason: null },
      update_json: { allowed: true, reason: null },
      delete: { allowed: true, reason: null },
    },
    json_fields: jsonFields,
  }
}

const listState = (items: unknown[]) => ({ items, fingerprints: items.map((_, i) => `fp${i}`), version: 'v', error: null })

/** 每個產生參數的函式在固定的輸入下送出的請求。Every request the builders produce. */
function produced(): Record<string, ActionRequest> {
  const plain: JsonFieldSpec = { title: '清單', item_schema: { properties: { item: {} } } }
  const history: JsonFieldSpec = { title: '職位', item_schema: { properties: { company: {}, ended: {} } } }
  const all = () => true
  const target = (field: string, item: unknown): MenuItem => ({ field, title: '清單', index: 2, fingerprint: 'fp', item, summary: '摘要' })
  const active = personItemMenu(target('Company', { company: 'QBC', ended: '' }), history, all)
  const left = personItemMenu(target('Company', { company: 'QBC', ended: '2026-01-01', hidden: true }), history, all)
  const followup = personItemMenu(target('Followups_JSON', { item: 'N1', status: 'open' }), plain, all)
  const followupDone = personItemMenu(target('Followups_JSON', { item: 'N1', status: 'done' }), plain, all)
  const goal = personItemMenu(target('Goals_JSON', { goal: 'N1' }), plain, all)
  const goalDone = personItemMenu(target('Goals_JSON', { goal: 'N1', status: 'done' }), plain, all)

  const person = handlerInfo(PERSON)
  const personNote = noteOf('PP_1', { Followups_JSON: listState([{ item: 'N1' }]), Company: listState([{ company: 'QBC' }]) })
  const coach = handlerInfo(COACH)
  const recordings = [
    { date: '2026-11-01', score: 80, transcript: 'Hello', comment: '', audio: '' },
    { date: '2026-11-02', score: 91, transcript: 'Hi', comment: '', audio: '' },
  ]
  const coachNote = noteOf('SC_1', { Recordings: listState(recordings) })
  const maki = { audio: 'maki.mp3', speaker: '弦巻マキ', avatar: '弦巻マキ.jpg' }
  const audioNote = noteOf('SC_1', {
    References: listState([{ content: 'Nice to meet you.', audios: [maki] }]), Prompt_Audios: listState([maki]),
  })
  const expression = handlerInfo('expression_correction')
  const masterNote = noteOf('EM_1', { Answer_Audios: listState([{ audio: 'a.mp3', speaker: 'AI', avatar: 'none' }]) })

  const clip = { audio: 'clip.mp3', speaker: ' Ann ', avatar: '' }
  const reference: AudioTarget = { key: 'References:0', label: '', field_name: 'References', index: '0' }
  const prompt: AudioTarget = { key: 'Prompt_Audios:JA', label: '', field_name: 'Prompt_Audios', index: 'JA' }

  return {
    'menu.hide': menuRequest(active, '在卡面隱藏'),
    'menu.show': menuRequest(left, '在卡面顯示'),
    'menu.end': menuRequest(active, '離職'),
    'menu.restore': menuRequest(left, '恢復現職'),
    'menu.remove': menuRequest(active, '刪除'),
    'reorder.move': { handler: PERSON, action: 'move_item', params: moveItemParams('Company', 2, 'fp', '現職', 0) },
    'menu.followup_done': menuRequest(followup, '標成完成'),
    'menu.followup_open': menuRequest(followupDone, '改回進行中'),
    'menu.goal_done': menuRequest(goal, '達成'),
    'menu.goal_dropped': menuRequest(goal, '放棄'),
    'menu.goal_open': menuRequest(goalDone, '重開'),
    'link.pdel': linkRequest('pdel-Followups_JSON-0_fp0-PP_1', personNote, person),
    'link.pdone': linkRequest('pdone-Followups_JSON-0_fp0-PP_1', personNote, person),
    'link.pend': linkRequest('pend-Company-0_fp0-PP_1', personNote, person),
    'link.pmask_on': linkRequest('pmask-Display_Name-on-PP_1', personNote, person),
    'link.pmask_off': linkRequest('pmask-Display_Name-off-PP_1', personNote, person),
    'link.del': linkRequest('del-Recordings-last-SC_1', coachNote, coach),
    'link.aud_reference': linkRequest('aud-References-0_0-SC_1', audioNote, coach),
    'link.aud_prompt': linkRequest('aud-Prompt_Audios-0-SC_1', audioNote, coach),
    'link.aud_expression': linkRequest('aud-Answer_Audios-0-EM_1', masterNote, expression),
    'toggle.hidden': { handler: PERSON, action: 'set_toggle', params: toggleParams({ name: 'hidden', title: '', field: 'Photo', on: false }) },
    'lists.delete_entry': {
      handler: COACH, action: 'delete_entry',
      params: deleteEntryParams('References', 0, { content: 'Nice to meet you.', audios: [] }),
    },
    'audio.coach_reference': { handler: COACH, action: 'add_audio', params: addAudioParams(reference, clip) },
    'audio.trilingual_prompt': {
      handler: 'speaking_trilingual', action: 'add_audio',
      params: addAudioParams(prompt, { audio: 'clip.mp3', speaker: '', avatar: 'avatar_ann.png' }),
    },
  }
}

describe('web action requests', () => {
  it('match the shared contract exactly (no extra or missing parameters)', () => {
    // 多送一個鍵（例如待追蹤帶 field）後端就回 422：比對整份，不用 toMatchObject
    expect(produced()).toEqual(CONTRACT.requests)
  })
})
