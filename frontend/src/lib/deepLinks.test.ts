import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { WEB_DEEP_LINK_ACTIONS, deepLinkStart, parseDeepLink, parseItemRef, planDeepLink, sectionFocus } from './deepLinks'
import type { GenericNoteDetail, HandlerInfo, JsonFieldState } from '../types/api'

/** 前後端共用的案例（後端 tests/test_deep_link_cases.py 讀同一份）。The shared cases. */
interface SharedCases {
  payloads: { payload: string; parsed: Record<string, string> | null }[]
  links: { href: string; start: string | null }[]
}
const CASES = JSON.parse(
  readFileSync(new URL('../../../shared/deep_link_cases.json', import.meta.url), 'utf-8'),
) as SharedCases

describe('shared deep-link cases', () => {
  it.each(CASES.payloads)('parses $payload like the backend', ({ payload, parsed }) => {
    const link = parseDeepLink(payload)
    if (parsed === null) {
      expect(link).toBeNull()
    } else if (parsed.action === 'gen') {
      expect(link).toEqual({ action: 'gen', targetId: parsed.target_id })
    } else {
      expect(link).toEqual({ action: parsed.action, field: parsed.field, index: parsed.index, cardId: parsed.card_id })
    }
  })

  it.each(CASES.links)('reads the start parameter of $href', ({ href, start }) => {
    expect(deepLinkStart(href)).toBe(start)
  })

  it('leaves recording and AI speech to Telegram', () => {
    expect(WEB_DEEP_LINK_ACTIONS).not.toContain('rec')
    expect(WEB_DEEP_LINK_ACTIONS).not.toContain('ttsaudio')
  })
})

const open = { supported: true, reason: null }

function handler(name: string, extra: Partial<HandlerInfo> = {}): HandlerInfo {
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

const state = (items: unknown[]): JsonFieldState => ({ items, fingerprints: items.map((_, i) => `fp${i}`), version: 'v', error: null })

function note(fields: Record<string, string>, jsonFields: Record<string, JsonFieldState> = {}): GenericNoteDetail {
  return {
    note_id: 5,
    note_type: 'X',
    tags: [],
    cards: [],
    fields: Object.entries({ Card_ID: 'PP_1', ...fields }).map(([name, value]) => ({ name, value })),
    handler: 'x',
    permissions: {
      update_fields: { allowed: true, reason: null },
      update_json: { allowed: true, reason: null },
      delete: { allowed: true, reason: null },
    },
    json_fields: jsonFields,
  }
}

const plan = (payload: string, n: GenericNoteDetail, h?: HandlerInfo) => planDeepLink(parseDeepLink(payload)!, { note: n, handler: h })

describe('planDeepLink: person card', () => {
  const person = handler('person_profile', { card_sections: { work: ['Company', 'Education'], dates: ['Birthday'] } })
  const card = note(
    { Display_Name: '田中さん', Company: '[]', Education: '[]', Birthday: '', Followups_JSON: '[]', Photo: '' },
    { Company: state([{ company: 'QBC' }]), Education: state([]), Followups_JSON: state([{ item: 'N1' }]) },
  )

  it('refuses a link from another card', () => {
    expect(plan('pview-Display_Name-none-PP_2', card, person)).toMatchObject({ kind: 'error' })
  })

  it('opens the fields dialog, adding to a list or focusing a field', () => {
    expect(plan('pview-Display_Name-none-PP_1', card, person)).toEqual({ kind: 'fields', focus: null })
    expect(plan('padd-Followups_JSON-none-PP_1', card, person)).toEqual({ kind: 'fields', focus: { field: 'Followups_JSON', add: true } })
    expect(plan('pfld-Photo-none-PP_1', card, person)).toEqual({ kind: 'fields', focus: { field: 'Photo' } })
    expect(plan('pedit-Display_Name-none-PP_1', card, person)).toEqual({ kind: 'fields', focus: { field: 'Display_Name' } })
  })

  it('asks which field when a section has several, else goes straight there', () => {
    expect(plan('psec-work-none-PP_1', card, person)).toEqual({ kind: 'choose-field', title: '要新增哪一項？', fields: ['Company', 'Education'] })
    // 只有一欄、而且是文字欄位：直接定位修改
    expect(plan('psec-dates-none-PP_1', card, person)).toEqual({ kind: 'fields', focus: { field: 'Birthday' } })
    expect(plan('psec-nope-none-PP_1', card, person)).toMatchObject({ kind: 'error' })
    expect(sectionFocus('Company', card.json_fields)).toEqual({ field: 'Company', add: true })
  })

  it('opens the item menu at the item a long press points at', () => {
    expect(plan('pitm-Company-0_fp0-PP_1', card, person)).toEqual({
      kind: 'fields', focus: { field: 'Company', index: 0, fingerprint: 'fp0', menu: true },
    })
    expect(plan('pitm-Company-x-PP_1', card, person)).toMatchObject({ kind: 'error' })
  })

  it('confirms delete and done, strikes out directly', () => {
    const remove = plan('pdel-Followups_JSON-0_fp0-PP_1', card, person)
    expect(remove).toMatchObject({ kind: 'run', request: { action: 'remove_item', params: { field: 'Followups_JSON', index: 0, fingerprint: 'fp0' } } })
    expect(remove.kind === 'run' && remove.request.confirm?.destructive).toBe(true)
    const done = plan('pdone-Followups_JSON-0_fp0-PP_1', card, person)
    expect(done).toMatchObject({ kind: 'run', request: { action: 'set_followup_status', params: { index: 0, fingerprint: 'fp0', status: 'done' } } })
    expect(done.kind === 'run' && done.request.confirm).toBeTruthy()
    const end = plan('pend-Company-0_fp0-PP_1', card, person)
    expect(end).toMatchObject({ kind: 'run', request: { action: 'set_history_status', params: { field: 'Company', ended: true }, label: '標成離職' } })
    expect(end.kind === 'run' && end.request.confirm).toBeUndefined()
  })

  it('flips name masking to the state the link names (on = masked)', () => {
    expect(plan('pmask-Display_Name-on-PP_1', card, person)).toMatchObject({
      kind: 'run', request: { action: 'set_toggle', params: { name: 'text_unmasked', field: null, on: false } },
    })
    expect(plan('pmask-Display_Name-off-PP_1', card, person)).toMatchObject({ kind: 'run', request: { params: { on: true } } })
    expect(plan('pmask-Display_Name-maybe-PP_1', card, person)).toMatchObject({ kind: 'error' })
  })

  it('opens the topics dialog', () => {
    expect(plan('ptopic-Display_Name-none-PP_1', card, person)).toEqual({ kind: 'topics' })
  })
})

describe('planDeepLink: speaking card', () => {
  const coach = handler('speaking_coach', {
    action_schemas: {
      add_audio: { properties: { field_name: { enum: ['Prompt_Audios', 'References'] } } },
      delete_entry: { properties: { field_name: { enum: ['Recordings', 'References', 'Prompt_Audios'] } } },
    },
  })
  const recordings = [{ date: '2026-11-01' }, { date: '2026-11-02' }]
  const card = note({ Card_ID: 'SC_1' }, { Recordings: state(recordings), References: state([{ content: 'Hi' }]), Prompt_Audios: state([]) })

  it('deletes an entry after confirming, sending the entry it saw', () => {
    const last = plan('del-Recordings-last-SC_1', card, coach)
    expect(last).toMatchObject({ kind: 'run', request: { action: 'delete_entry', params: { field_name: 'Recordings', index: 1, expected: recordings[1] } } })
    expect(last.kind === 'run' && last.request.confirm?.message).toContain('2026-11-02')
    expect(plan('del-Recordings-5-SC_1', card, coach)).toMatchObject({ kind: 'error' })
    expect(plan('del-Prompt_Audios-0-SC_1', card, coach)).toEqual({ kind: 'error', message: '正面語音已經沒有資料。' })
  })

  it('opens the add-audio dialog at the slot the link names', () => {
    expect(plan('addaudio-References-0-SC_1', card, coach)).toEqual({ kind: 'add-audio', initialTarget: 'References:0' })
    expect(plan('addaudio-Prompt_Audios-none-SC_1', card, coach)).toEqual({ kind: 'add-audio', initialTarget: 'Prompt_Audios:last' })
    expect(plan('addaudio-References-3-SC_1', card, coach)).toMatchObject({ kind: 'error' })
  })
})

describe('parseItemRef', () => {
  it('splits the index and the fingerprint', () => {
    expect(parseItemRef('3_1ks3weh')).toEqual({ index: 3, fingerprint: '1ks3weh' })
    expect(parseItemRef('3')).toBeNull()
    expect(parseItemRef('none')).toBeNull()
  })
})
