import { describe, expect, it } from 'vitest'
// 直接讀純資料的模組：引擎入口會帶進需要瀏覽器的繪圖套件
import { TOPIC_STATUS_LABELS } from '@/features/graph-views/engines/topic-tree/core/status'
import { STUDY_STATUS_DOT, STUDY_STATUS_LABEL, isStudyStatus } from './studyStatus'

describe('isStudyStatus', () => {
  it('accepts the four statuses only', () => {
    for (const status of ['new', 'learning', 'review', 'suspended']) expect(isStudyStatus(status)).toBe(true)
    for (const value of ['', 'ghost', 'toString', 'constructor', null, undefined, 2]) expect(isStudyStatus(value)).toBe(false)
  })

  it('has a label and a colour for every status', () => {
    expect(Object.keys(STUDY_STATUS_DOT).sort()).toEqual(Object.keys(STUDY_STATUS_LABEL).sort())
  })

  it('matches the topic tree engine, which keeps its own copy', () => {
    expect(TOPIC_STATUS_LABELS).toEqual(STUDY_STATUS_LABEL)
  })
})
