import { describe, expect, it } from 'vitest'
import { STUDY_STATUS_DOT, STUDY_STATUS_LABEL, isStudyStatus } from './studyStatus'

describe('isStudyStatus', () => {
  it('accepts the four statuses only', () => {
    for (const status of ['new', 'learning', 'review', 'suspended']) expect(isStudyStatus(status)).toBe(true)
    for (const value of ['', 'ghost', 'toString', 'constructor', null, undefined, 2]) expect(isStudyStatus(value)).toBe(false)
  })

  it('has a label and a colour for every status', () => {
    expect(Object.keys(STUDY_STATUS_DOT).sort()).toEqual(Object.keys(STUDY_STATUS_LABEL).sort())
  })
})
