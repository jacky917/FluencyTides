import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { FillProposal } from '../../types/api'
import { ProposalEditor } from '../person/ProposalEditor'
import { diffChange } from '../../lib/diffChange'
import { DiffCard } from './DiffCard'

/** 卡片裡的 + 與 − 依序是哪些。The signs of the card's lines, in order. */
function signs(html: string): string[] {
  return [...html.matchAll(/aria-hidden="true"[^>]*>([+−])</g)].map((match) => match[1])
}

describe('diffChange', () => {
  it('names the change from which sides have content', () => {
    expect(diffChange(null, 'new')).toBe('add')
    expect(diffChange('old', undefined)).toBe('remove')
    expect(diffChange('old', 'new')).toBe('modify')
    expect(diffChange(null, false)).toBeNull()
  })
})

describe('DiffCard', () => {
  it('shows an addition as one + line', () => {
    const html = renderToStaticMarkup(<DiffCard added="麵屋・店長" />)
    expect(html).toContain('data-diff="add"')
    expect(signs(html)).toEqual(['+'])
    expect(html).toContain('新增：')
  })

  it('shows a removal as one − line', () => {
    const html = renderToStaticMarkup(<DiffCard removed="公司不明" />)
    expect(html).toContain('data-diff="remove"')
    expect(signs(html)).toEqual(['−'])
    expect(html).toContain('刪除：')
  })

  it('shows a modification as a − line followed by a + line, with one control', () => {
    const html = renderToStaticMarkup(
      <DiffCard removed="拉麵炒飯・打工" added="拉麵炒飯・廚房打工" control={<input type="checkbox" />} />,
    )
    expect(html).toContain('data-diff="modify"')
    expect(signs(html)).toEqual(['−', '+'])
    expect(html.match(/type="checkbox"/g)).toHaveLength(1)
    expect(html.indexOf('修改前：')).toBeLessThan(html.indexOf('修改後：'))
  })

  it('tints only read-only lines, not an editable one', () => {
    const tinted = renderToStaticMarkup(<DiffCard removed="京都" added="大阪" />)
    expect(tinted).toContain('bg-diff-remove')
    expect(tinted).toContain('bg-diff-add')

    const form = renderToStaticMarkup(<DiffCard removed="京都" added={<textarea />} addedEditable />)
    expect(form).toContain('bg-diff-remove')
    expect(form).not.toContain('bg-diff-add')
    expect(form).toContain('border-diff-add-border')
  })

  it('renders nothing when there is no change', () => {
    expect(renderToStaticMarkup(<DiffCard />)).toBe('')
  })
})

describe('ProposalEditor as a diff', () => {
  const base = { heading: '工作經歷', selected: true, saved: false, disabled: false, onSelect: () => {}, onChange: () => {} }

  it('shows striking out an entry as a modification, not as a new entry', () => {
    const proposal: FillProposal = {
      kind: 'history_end',
      data: { field: 'Company', index: 4, fingerprint: 'fmzy4u', text: '拉麵炒飯・打工', reason: '現職QBC' },
    }
    const html = renderToStaticMarkup(<ProposalEditor {...base} proposal={proposal} />)
    expect(html).toContain('data-diff="modify"')
    expect(signs(html)).toEqual(['−', '+'])
    expect(html).toContain('（已劃掉）')
    expect(html).toContain('依據：現職QBC')
  })

  it('shows a new entry as an addition', () => {
    const proposal: FillProposal = {
      kind: 'history_add',
      data: { field: 'Company', item: { company: '麵屋', title: '店長' }, reason: '下個月開始' },
    }
    expect(renderToStaticMarkup(<ProposalEditor {...base} proposal={proposal} />)).toContain('data-diff="add"')
  })

  it('shows replacing a filled text field as a modification, and appending as an addition', () => {
    const replace: FillProposal = { kind: 'field', data: { field: 'Hometown', value: '大阪', mode: 'replace' } }
    const append: FillProposal = { kind: 'field', data: { field: 'Hometown', value: '大阪', mode: 'append' } }
    expect(renderToStaticMarkup(<ProposalEditor {...base} proposal={replace} before="京都" />)).toContain(
      'data-diff="modify"',
    )
    expect(renderToStaticMarkup(<ProposalEditor {...base} proposal={replace} before="" />)).toContain(
      'data-diff="add"',
    )
    expect(renderToStaticMarkup(<ProposalEditor {...base} proposal={append} before="京都" />)).toContain(
      'data-diff="add"',
    )
  })

  it('keeps editable proposals and the write-mode choice untinted', () => {
    const replace: FillProposal = { kind: 'field', data: { field: 'Hometown', value: '大阪', mode: 'replace' } }
    const html = renderToStaticMarkup(<ProposalEditor {...base} proposal={replace} before="京都" />)
    // 舊值是唯讀文字（紅底）；新值是表單、寫法是控制項，都不上綠底
    expect(html).toContain('bg-diff-remove')
    expect(html).not.toContain('bg-diff-add')
    expect(html).toContain('取代原本的')

    const strike: FillProposal = {
      kind: 'history_end',
      data: { field: 'Company', index: 4, fingerprint: 'fmzy4u', text: '拉麵炒飯・打工' },
    }
    expect(renderToStaticMarkup(<ProposalEditor {...base} proposal={strike} />)).toContain('bg-diff-add')
  })
})
