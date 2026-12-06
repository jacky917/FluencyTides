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
      expect(link).toEqual({ kind: 'gen', targetId: parsed.target_id })
    } else {
      expect(link).toEqual({ kind: 'card', action: parsed.action, field: parsed.field, index: parsed.index, cardId: parsed.card_id })
    }
  })

  it.each(CASES.links)('reads the start parameter of $href', ({ href, start }) => {
    expect(deepLinkStart(href)).toBe(start)
  })

  it('leaves recording to Telegram', () => {
    expect(WEB_DEEP_LINK_ACTIONS).not.toContain('rec')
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
const broken: JsonFieldState = { items: [], fingerprints: [], version: 'v', error: 'JSON 解析失敗' }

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

const plan = (payload: string, n: GenericNoteDetail, h: HandlerInfo) => planDeepLink(parseDeepLink(payload)!, { note: n, handler: h })

describe('planDeepLink: person card', () => {
  const person = handler('person_profile', { card_sections: { work: ['Company', 'Education'], dates: ['Birthday'] } })
  const card = note(
    { Display_Name: '田中さん', Company: '[]', Education: '[]', Birthday: '', Followups_JSON: '[]', Photo: '', Gifts_JSON: '' },
    { Company: state([{ company: 'QBC' }]), Education: state([]), Followups_JSON: state([{ item: 'N1' }]), Gifts_JSON: broken },
  )
  const at = (field: string, extra: object = {}) => ({ noteId: 5, field, ...extra })

  it('refuses a link from another card', () => {
    expect(plan('pview-Display_Name-none-PP_2', card, person)).toMatchObject({ kind: 'error' })
  })

  it('opens the fields dialog, adding to a list or focusing a field', () => {
    expect(plan('pview-Display_Name-none-PP_1', card, person)).toEqual({ kind: 'fields', focus: null })
    expect(plan('padd-Followups_JSON-none-PP_1', card, person)).toEqual({ kind: 'fields', focus: at('Followups_JSON', { add: true }) })
    expect(plan('pfld-Photo-none-PP_1', card, person)).toEqual({ kind: 'fields', focus: at('Photo') })
    expect(plan('pedit-Display_Name-none-PP_1', card, person)).toEqual({ kind: 'fields', focus: at('Display_Name') })
    expect(plan('pphoto-Photo-none-PP_1', card, person)).toEqual({ kind: 'fields', focus: at('Photo') })
  })

  it('asks which field when a section has several, else goes straight there', () => {
    expect(plan('psec-work-none-PP_1', card, person)).toEqual({ kind: 'choose-field', title: '要新增哪一項？', fields: ['Company', 'Education'] })
    // 只有一欄、而且是文字欄位：直接定位修改
    expect(plan('psec-dates-none-PP_1', card, person)).toEqual({ kind: 'fields', focus: at('Birthday') })
    expect(plan('psec-nope-none-PP_1', card, person)).toMatchObject({ kind: 'error' })
    expect(sectionFocus(card, 'Company')).toEqual(at('Company', { add: true }))
    expect(sectionFocus(card, 'Birthday')).toEqual(at('Birthday'))
  })

  it('opens the item menu at the item a long press points at', () => {
    expect(plan('pitm-Company-0_fp0-PP_1', card, person)).toEqual({
      kind: 'fields', focus: at('Company', { index: 0, fingerprint: 'fp0', menu: true }),
    })
    expect(plan('pitm-Company-x-PP_1', card, person)).toMatchObject({ kind: 'error' })
  })

  it('confirms delete and done, strikes out directly', () => {
    // 參數本身由 actionContract.test.ts 和後端的模型比對；這裡看確認與文字
    const remove = plan('pdel-Followups_JSON-0_fp0-PP_1', card, person)
    expect(remove.kind === 'run' && remove.request.confirm?.destructive).toBe(true)
    const done = plan('pdone-Followups_JSON-0_fp0-PP_1', card, person)
    expect(done.kind === 'run' && done.request.confirm).toBeTruthy()
    const end = plan('pend-Company-0_fp0-PP_1', card, person)
    expect(end).toEqual({ kind: 'run', request: {
      action: 'set_history_status', params: { field: 'Company', index: 0, fingerprint: 'fp0', ended: true },
      label: '標成離職', success: '已標成離職',
    } })
  })

  it('says a broken list is broken, not that the card is stale', () => {
    for (const verb of ['pitm', 'pdel', 'pdone', 'pend']) {
      const result = plan(`${verb}-Gifts_JSON-0_fp0-PP_1`, card, person)
      expect(result.kind === 'error' && result.message).toContain('資料格式壞了')
    }
  })

  it('flips name masking to the state the link names (on = masked)', () => {
    expect(plan('pmask-Display_Name-on-PP_1', card, person)).toMatchObject({ kind: 'run', request: { label: '改成內文遮名字' } })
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
  const recordings = [{ date: '2026-11-01' }, { date: '2026-11-02' }, 'old text']
  const card = note({ Card_ID: 'SC_1' }, { Recordings: state(recordings), References: state([{ content: 'Hi' }]), Prompt_Audios: state([]) })

  it('deletes an entry after confirming, sending the entry it saw', () => {
    const second = plan('del-Recordings-1-SC_1', card, coach)
    expect(second).toMatchObject({ kind: 'run', request: { action: 'delete_entry' } })
    expect(second.kind === 'run' && second.request.params).toEqual({ field_name: 'Recordings', index: 1, expected: recordings[1] })
    expect(second.kind === 'run' && second.request.confirm?.message).toContain('2026-11-02')
    expect(plan('del-Recordings-5-SC_1', card, coach)).toMatchObject({ kind: 'error' })
    expect(plan('del-Prompt_Audios-0-SC_1', card, coach)).toEqual({ kind: 'error', message: '正面語音已經沒有資料。' })
  })

  it('refuses an entry the web cannot delete instead of sending a request that fails', () => {
    // 不是物件的舊資料沒有 expected 可送，後端一定回 422
    const result = plan('del-Recordings-last-SC_1', card, coach)
    expect(result.kind === 'error' && result.message).toContain('網頁不能刪')
  })

  it('says a broken list is broken', () => {
    const corrupted = note({ Card_ID: 'SC_1' }, { Recordings: broken, References: broken })
    for (const payload of ['del-Recordings-0-SC_1', 'addaudio-References-0-SC_1']) {
      const result = plan(payload, corrupted, coach)
      expect(result.kind === 'error' && result.message).toContain('資料格式壞了')
    }
  })

  it('opens the add-audio dialog at the slot the link names', () => {
    expect(plan('addaudio-References-0-SC_1', card, coach)).toEqual({ kind: 'add-audio', initialTarget: 'References:0' })
    expect(plan('addaudio-Prompt_Audios-none-SC_1', card, coach)).toEqual({ kind: 'add-audio', initialTarget: 'Prompt_Audios:last' })
    expect(plan('addaudio-References-3-SC_1', card, coach)).toMatchObject({ kind: 'error' })
  })

  it('opens the AI voice dialog at the position the link names', () => {
    const card = note({ Card_ID: 'SC_1', References: '[]', Prompt_Audios: '[]' }, { References: state([{ content: 'Hi' }]) })
    expect(plan('ttsaudio-References-0-SC_1', card, coach)).toEqual({ kind: 'tts-audio', field: 'References', index: '0' })
    expect(plan('ttsaudio-Prompt_Audios-none-SC_1', card, coach)).toEqual({ kind: 'tts-audio', field: 'Prompt_Audios', index: 'none' })
    // 欄位不在（卡面比筆記舊）就說卡面過時；要念什麼、能不能念交給後端
    expect(plan('ttsaudio-Answer_Audios-none-SC_1', card, coach)).toMatchObject({ kind: 'error' })
    // 表達卡的連結位置一律是 none，原樣交給後端
    const master = note({ Card_ID: 'SC_1', Answer_Audios: '[]' })
    expect(plan('ttsaudio-Answer_Audios-none-SC_1', master, coach)).toEqual({ kind: 'tts-audio', field: 'Answer_Audios', index: 'none' })
    const corrupted = note({ Card_ID: 'SC_1', References: '[' }, { References: broken })
    const result = plan('ttsaudio-References-0-SC_1', corrupted, coach)
    expect(result.kind === 'error' && result.message).toContain('資料格式壞了')
  })

  it('deletes the clip a long-pressed avatar points at, with the clip as seen', () => {
    const maki = { audio: 'maki.mp3', speaker: '弦巻マキ', avatar: '' }
    const kou = { audio: 'kou.mp3', speaker: '水奈瀬コウ', avatar: '' }
    const card = note(
      { Card_ID: 'SC_1' },
      { References: state([{ content: 'はじめまして', audios: [maki, kou] }]), Prompt_Audios: state([maki]) },
    )
    const reference = plan('aud-References-0_1-SC_1', card, coach)
    expect(reference).toMatchObject({ kind: 'run', request: {
      action: 'delete_audio', params: { field_name: 'References', index: 0, audio_index: 1, expected: kou },
      confirm: { destructive: true },
    } })
    expect(reference.kind === 'run' && reference.request.confirm?.message).toContain('水奈瀬コウ')
    expect(reference.kind === 'run' && reference.request.confirm?.message).toContain('はじめまして')
    expect(plan('aud-Prompt_Audios-0-SC_1', card, coach)).toMatchObject({ kind: 'run', request: {
      params: { field_name: 'Prompt_Audios', index: 0, audio_index: null, expected: maki },
    } })
    // 位置格式要配合欄位：參考回答是「回答_語音」，其他是一個數字
    expect(plan('aud-References-0-SC_1', card, coach)).toMatchObject({ kind: 'error' })
    expect(plan('aud-Prompt_Audios-0_0-SC_1', card, coach)).toMatchObject({ kind: 'error' })
    // 卡面過時：那段語音已經不在
    const gone = plan('aud-References-0_5-SC_1', card, coach)
    expect(gone.kind === 'error' && gone.message).toContain('已經不在')
    expect(plan('aud-Answer_Audios-0-SC_1', card, coach)).toMatchObject({ kind: 'error' })
  })

  it('opens the wrench menu of an avatar row: upload, and its clips to delete', () => {
    const maki = { audio: 'maki.mp3', speaker: '弦巻マキ', avatar: '' }
    const kou = { audio: 'kou.mp3', speaker: '水奈瀬コウ', avatar: '' }
    const card = note(
      { Card_ID: 'SC_1' },
      { References: state([{ content: 'はじめまして', audios: [maki, kou] }, { content: 'Hi' }]), Prompt_Audios: state([maki]) },
    )
    const reference = plan('amenu-References-0-SC_1', card, coach)
    expect(reference).toMatchObject({ kind: 'audio-menu', menu: {
      title: expect.stringContaining('語音'), subtitle: '回答 1：はじめまして', upload: 'References:0',
    } })
    const clips = reference.kind === 'audio-menu' ? reference.menu.clips : []
    expect(clips.map((clip) => clip.label)).toEqual(['1. 弦巻マキ', '2. 水奈瀬コウ'])
    // 刪除帶上看到的那段（和長按的 aud 相同），而且先確認
    expect(clips[1].request).toMatchObject({
      action: 'delete_audio', params: { field_name: 'References', index: 0, audio_index: 1, expected: kou }, confirm: { destructive: true },
    })
    // 正面語音：位置是 none，上傳加在最後
    const prompt = plan('amenu-Prompt_Audios-none-SC_1', card, coach)
    expect(prompt).toMatchObject({ kind: 'audio-menu', menu: { subtitle: null, upload: 'Prompt_Audios:last' } })
    expect(prompt.kind === 'audio-menu' && prompt.menu.clips[0].request.params).toEqual(
      { field_name: 'Prompt_Audios', index: 0, audio_index: null, expected: maki },
    )
    // 沒有語音的回答只能上傳
    expect(plan('amenu-References-1-SC_1', card, coach)).toMatchObject({ kind: 'audio-menu', menu: { upload: 'References:1', clips: [] } })
  })

  it('refuses a wrench that does not match the row', () => {
    const card = note({ Card_ID: 'SC_1' }, { References: state([{ content: 'Hi' }]), Prompt_Audios: state([]) })
    // 位置格式要配合欄位：參考回答是回答的序號，音檔清單是 none
    expect(plan('amenu-References-none-SC_1', card, coach)).toMatchObject({ kind: 'error' })
    expect(plan('amenu-Prompt_Audios-0-SC_1', card, coach)).toMatchObject({ kind: 'error' })
    const gone = plan('amenu-References-3-SC_1', card, coach)
    expect(gone.kind === 'error' && gone.message).toContain('已經不在')
    expect(plan('amenu-Answer_Audios-none-SC_1', card, coach)).toMatchObject({ kind: 'error' })
    const corrupted = note({ Card_ID: 'SC_1' }, { References: broken })
    const result = plan('amenu-References-0-SC_1', corrupted, coach)
    expect(result.kind === 'error' && result.message).toContain('資料格式壞了')
  })

  it('opens the trilingual slots the templates link to', () => {
    const trilingual = handler('speaking_trilingual', {
      action_schemas: { add_audio: { properties: { field_name: { enum: ['Prompt_Audios', 'References_JA'] } } } },
    })
    const tri = note({ Card_ID: 'ST_1' }, { References_JA: state([{ content: 'はじめまして' }]), Prompt_Audios: state([]) })
    expect(plan('addaudio-Prompt_Audios-JA-ST_1', tri, trilingual)).toEqual({ kind: 'add-audio', initialTarget: 'Prompt_Audios:JA' })
    expect(plan('addaudio-References_JA-0-ST_1', tri, trilingual)).toEqual({ kind: 'add-audio', initialTarget: 'References_JA:0' })
    // 三語卡的正面語音每個語言一條，沒有「最後」
    expect(plan('addaudio-Prompt_Audios-none-ST_1', tri, trilingual)).toMatchObject({ kind: 'error' })
  })
})

describe('planDeepLink: every intercepted action', () => {
  // 卡面攔下後就不開 TG：名單內的每個動作都要有處理，不能落到「沒有作用」
  const everything = handler('x', {
    card_sections: { work: ['Company'] },
    action_schemas: { add_audio: { properties: { field_name: { enum: ['References'] } } } },
  })
  const card = note(
    { Company: '[]', References: '[]', Recordings: '[]' },
    {
      Company: state([{ company: 'QBC' }]), References: state([{ content: 'Hi' }]), Recordings: state([{ date: 'd' }]),
      Prompt_Audios: state([{ audio: 'a.mp3', speaker: 'AI', avatar: '' }]),
    },
  )
  const links: Record<(typeof WEB_DEEP_LINK_ACTIONS)[number], string> = {
    padd: 'padd-Company-none-PP_1',
    psec: 'psec-work-none-PP_1',
    pitm: 'pitm-Company-0_fp0-PP_1',
    pdone: 'pdone-Company-0_fp0-PP_1',
    pend: 'pend-Company-0_fp0-PP_1',
    pdel: 'pdel-Company-0_fp0-PP_1',
    pedit: 'pedit-Company-none-PP_1',
    pfld: 'pfld-Company-none-PP_1',
    pview: 'pview-Company-none-PP_1',
    pphoto: 'pphoto-Company-none-PP_1',
    ptopic: 'ptopic-Company-none-PP_1',
    pmask: 'pmask-Company-on-PP_1',
    del: 'del-Recordings-0-PP_1',
    addaudio: 'addaudio-References-0-PP_1',
    ttsaudio: 'ttsaudio-References-0-PP_1',
    aud: 'aud-Prompt_Audios-0-PP_1',
    amenu: 'amenu-Prompt_Audios-none-PP_1',
  }

  it.each(WEB_DEEP_LINK_ACTIONS.map((action) => [action]))('routes %s', (action) => {
    expect(plan(links[action], card, everything).kind).not.toBe('error')
    expect(CASES.payloads.some(({ payload }) => payload.startsWith(`${action}-`))).toBe(true)
  })
})

describe('parseItemRef', () => {
  it('splits the index and the fingerprint', () => {
    expect(parseItemRef('3_1ks3weh')).toEqual({ index: 3, fingerprint: '1ks3weh' })
    expect(parseItemRef('3')).toBeNull()
    expect(parseItemRef('none')).toBeNull()
  })
})
