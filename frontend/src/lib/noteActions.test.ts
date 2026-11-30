import { describe, expect, it } from 'vitest'
import {
  actionChoices,
  audioTargets,
  canRunAction,
  deletableEntries,
  entryPreview,
  findToggle,
  insightSections,
  locateItem,
  personItemMenu,
  speakingFieldTitle,
  type ItemMenuEntry,
  type MenuItem,
} from './noteActions'
import type { GenericNoteDetail, HandlerInfo, JsonFieldSpec, JsonFieldState } from '../types/api'

const open = { supported: true, reason: null }

function handler(name: string, actionSchemas: Record<string, Record<string, unknown>>): HandlerInfo {
  return {
    name,
    title: name,
    note_types: [],
    capabilities: {
      create: { supported: false, reason: '—', channels: [], flow: null, deck: null, fixed_deck: null, note_type: null },
      read: open,
      update_fields: open,
      delete: open,
      actions: Object.keys(actionSchemas),
      graph: { supported: false, reason: '—', links: false },
    },
    create_schema: null,
    json_fields: [],
    media_fields: {},
    action_schemas: actionSchemas,
  }
}

const fieldEnum = (...values: string[]) => ({ properties: { field_name: { enum: values } } })

function state(items: unknown[], fingerprints: string[] = items.map((_, i) => `fp${i}`)): JsonFieldState {
  return { items, fingerprints, version: 'v', error: null }
}

function note(jsonFields: Record<string, JsonFieldState> = {}, extra: Partial<GenericNoteDetail> = {}): GenericNoteDetail {
  return {
    note_id: 9,
    note_type: 'X',
    tags: [],
    cards: [],
    fields: [],
    handler: 'x',
    permissions: {
      update_fields: { allowed: true, reason: null },
      update_json: { allowed: false, reason: '—' },
      delete: { allowed: true, reason: null },
    },
    json_fields: jsonFields,
    ...extra,
  }
}

describe('actionChoices / canRunAction', () => {
  it('reads enums from the web action schemas', () => {
    const coach = handler('speaking_coach', { delete_entry: fieldEnum('Recordings', 'References') })
    expect(actionChoices(coach, 'delete_entry', 'field_name')).toEqual(['Recordings', 'References'])
    expect(actionChoices(coach, 'add_audio', 'field_name')).toEqual([])
    expect(canRunAction(coach, 'delete_entry')).toBe(true)
    // 只給 TG 的動作後端不列，網頁就不能用
    expect(canRunAction(coach, 'add_recording')).toBe(false)
    expect(canRunAction(undefined, 'delete_entry')).toBe(false)
  })
})

describe('locateItem', () => {
  const current = state(['a', 'b', 'c'], ['x', 'y', 'y'])

  it('uses the index when its fingerprint still matches', () => {
    expect(locateItem(current, 0, 'x')).toBe(0)
  })

  it('finds the only item with the fingerprint when the index is stale', () => {
    expect(locateItem(state(['a', 'b'], ['x', 'z']), 1, 'x')).toBe(0)
  })

  it('gives up when the item is gone or ambiguous', () => {
    expect(locateItem(current, 0, 'nope')).toBeNull()
    expect(locateItem(current, 0, 'y')).toBeNull() // 兩筆同指紋、序號上的又不是
    expect(locateItem(current, 5, undefined)).toBeNull()
  })

  it('checks only the index without a fingerprint', () => {
    expect(locateItem(current, 2, undefined)).toBe(2)
  })
})

describe('findToggle', () => {
  it('matches the name and the field', () => {
    const toggles = [
      { name: 'text_unmasked', title: 'AI 內文不遮名字', field: null, on: false },
      { name: 'hidden', title: '在卡面隱藏', field: 'Photo', on: true },
    ]
    expect(findToggle(note({}, { toggles }), 'hidden', 'Photo')?.on).toBe(true)
    expect(findToggle(note({}, { toggles }), 'text_unmasked')?.field).toBeNull()
    expect(findToggle(note({}, { toggles }), 'hidden', 'Notes')).toBeUndefined()
    expect(findToggle(null, 'hidden', 'Photo')).toBeUndefined()
  })
})

describe('personItemMenu', () => {
  const plain: JsonFieldSpec = { title: '禮物', item_schema: { properties: { item: {} } } }
  const history: JsonFieldSpec = { title: '職位', item_schema: { properties: { company: {}, ended: {} } } }
  const all = () => true
  const target = (field: string, item: unknown, title = '清單'): MenuItem =>
    ({ field, title, index: 2, fingerprint: 'fp', item, summary: '摘要' })
  const labels = (entries: ItemMenuEntry[]) => entries.map((entry) => entry.label)
  const actionOf = (entries: ItemMenuEntry[], label: string) => {
    const entry = entries.find((e) => e.label === label)
    return entry?.kind === 'action' ? entry : undefined
  }

  it('offers hide, edit and delete for an ordinary item', () => {
    const entries = personItemMenu(target('Gifts_JSON', { item: '茶' }), plain, all)
    expect(labels(entries)).toEqual(['在卡面隱藏', '修改', '刪除'])
    expect(actionOf(entries, '在卡面隱藏')?.params).toEqual({ field: 'Gifts_JSON', index: 2, fingerprint: 'fp', hidden: true })
    // 刪除先確認；隱藏直接做
    expect(actionOf(entries, '刪除')?.confirm?.destructive).toBe(true)
    expect(actionOf(entries, '在卡面隱藏')?.confirm).toBeUndefined()
  })

  it('shows "show on card" for a hidden item', () => {
    expect(labels(personItemMenu(target('Gifts_JSON', { item: '茶', hidden: true }), plain, all))[0]).toBe('在卡面顯示')
  })

  it('strikes out history items; a position says leaving', () => {
    const active = personItemMenu(target('Company', { company: 'QBC', ended: '' }), history, all)
    expect(actionOf(active, '離職')?.params).toEqual({ field: 'Company', index: 2, fingerprint: 'fp', ended: true })
    const left = personItemMenu(target('Company', { company: 'QBC', ended: '2026-01-01' }), history, all)
    expect(actionOf(left, '恢復現職')?.params).toEqual({ field: 'Company', index: 2, fingerprint: 'fp', ended: false })
    const interest = personItemMenu(target('Interests', { value: '登山', ended: '' }), history, all)
    expect(labels(interest)).toContain('劃掉')
  })

  it('marks a follow-up done after confirming, and reopens without', () => {
    const openItem = personItemMenu(target('Followups_JSON', { item: 'N1', status: 'open' }), plain, all)
    expect(actionOf(openItem, '標成完成')?.confirm?.title).toBe('標成完成')
    // 待追蹤只有一個清單：動作不帶 field（後端的模型不收）
    expect(actionOf(openItem, '標成完成')?.params).toEqual({ index: 2, fingerprint: 'fp', status: 'done' })
    const done = personItemMenu(target('Followups_JSON', { item: 'N1', status: 'done' }), plain, all)
    expect(actionOf(done, '改回進行中')?.confirm).toBeUndefined()
  })

  it('offers the goal statuses TG offers', () => {
    expect(labels(personItemMenu(target('Goals_JSON', { goal: 'N1' }), plain, all))).toEqual(
      expect.arrayContaining(['達成', '放棄']),
    )
    const closed = personItemMenu(target('Goals_JSON', { goal: 'N1', status: 'done' }), plain, all)
    expect(actionOf(closed, '重開')?.params).toEqual({ index: 2, fingerprint: 'fp', status: 'open' })
  })

  it('leaves out actions the web cannot call, and only deletes a broken item', () => {
    const entries = personItemMenu(target('Gifts_JSON', { item: '茶' }), plain, (action) => action !== 'set_hidden')
    expect(labels(entries)).toEqual(['修改', '刪除'])
    expect(labels(personItemMenu(target('Gifts_JSON', '壞掉的字串'), plain, all))).toEqual(['刪除'])
  })

  it('offers "change the time" for lists with a time, focusing the first time key', () => {
    const timed: JsonFieldSpec = { ...history, time_keys: ['start', 'end'] }
    const entries = personItemMenu(target('Company', { company: 'QBC', ended: '' }), timed, all)
    expect(entries.find((e) => e.label === '改時間')).toEqual({ kind: 'edit', key: 'edit_time', label: '改時間', focus: 'start' })
    expect(labels(personItemMenu(target('Family_JSON', { name: 'Ken' }), { ...plain, time_keys: [] }, all))).not.toContain('改時間')
  })

  it('offers reordering only for a reorderable item when move_item is open', () => {
    const item = { ...target('Interests', { value: '登山', ended: '' }), reorderable: true }
    expect(labels(personItemMenu(item, history, all))).toEqual(['在卡面隱藏', '劃掉', '修改', '調整順序', '刪除'])
    expect(labels(personItemMenu(item, history, (action) => action !== 'move_item'))).not.toContain('調整順序')
    expect(labels(personItemMenu({ ...item, reorderable: false }, history, all))).not.toContain('調整順序')
  })
})

describe('speaking lists', () => {
  const coach = handler('speaking_coach', {
    add_audio: fieldEnum('Prompt_Audios', 'References'),
    delete_entry: fieldEnum('Recordings', 'References', 'Prompt_Audios'),
  })
  const trilingual = handler('speaking_trilingual', {
    add_audio: fieldEnum('Prompt_Audios', 'References_JA'),
    delete_entry: fieldEnum('Recordings_JA'),
  })
  const recordings = [{ date: '2026-11-01', score: 80 }, { date: '2026-11-02' }]
  const references = [{ content: 'Nice to meet you.' }, { content: 'How are you?' }]

  it('titles fields in Chinese, with the language for trilingual ones', () => {
    expect(speakingFieldTitle('Recordings')).toBe('歷史錄音')
    expect(speakingFieldTitle('References_JA')).toBe('參考範本（日）')
    expect(speakingFieldTitle('Other')).toBe('Other')
  })

  it('previews an entry by its content, else its date', () => {
    expect(entryPreview({ content: 'hi', date: 'x' })).toBe('hi')
    expect(entryPreview({ date: '2026-11-01' })).toBe('2026-11-01')
    expect(entryPreview('raw')).toBe('raw')
  })

  it('lists the coach card targets: the prompt at the end and each reference', () => {
    const targets = audioTargets(coach, note({ References: state(references) }))
    expect(targets.map((t) => [t.field_name, t.index])).toEqual([
      ['Prompt_Audios', 'last'], ['References', '0'], ['References', '1'],
    ])
    expect(targets[1].label).toBe('參考範本 1：Nice to meet you.')
  })

  it('lists one prompt slot per language on a trilingual card', () => {
    const targets = audioTargets(trilingual, note({ References_JA: state([references[0]]) }))
    expect(targets.map((t) => [t.field_name, t.index])).toEqual([
      ['Prompt_Audios', 'ZH'], ['Prompt_Audios', 'JA'], ['Prompt_Audios', 'EN'], ['References_JA', '0'],
    ])
  })

  it('lists deletable entries with what the page saw', () => {
    const groups = deletableEntries(coach, note({ Recordings: state(recordings), References: state([]) }))
    expect(groups.map((g) => g.field)).toEqual(['Recordings', 'References'])
    expect(groups[0].entries[0]).toEqual({ index: 0, label: '2026-11-01（80 分）', expected: recordings[0] })
    expect(groups[0].title).toBe('歷史錄音')
    expect(groups[1].entries).toEqual([])
    const withAudio = deletableEntries(coach, note({ References: state([{ content: 'Hi', audios: [{ audio: 'a.mp3' }] }]) }))
    expect(withAudio[0].entries[0].label).toBe('Hi（1 個音檔）')
  })

  it('marks an entry that is not an object as not deletable on the web', () => {
    // 網頁刪除一定要帶 expected；舊的字串資料沒有，後端一定回 422
    const groups = deletableEntries(coach, note({ Recordings: state(['old text']) }))
    expect(groups[0].entries[0]).toEqual({ index: 0, label: 'old text', expected: null })
  })

  it('has nothing for a card without these actions', () => {
    expect(audioTargets(handler('vocabulary_mining', {}), note())).toEqual([])
    expect(deletableEntries(undefined, note())).toEqual([])
  })
})

describe('insightSections', () => {
  it('uses TG titles and leaves out empty ones', () => {
    const sections = insightSections({ portrait: 'p', values: '家庭', communication: ' ', current_state: 'N1', cautions: '' })
    expect(sections).toEqual([{ label: '在意的事', text: '家庭' }, { label: '最近', text: 'N1' }])
  })
})
