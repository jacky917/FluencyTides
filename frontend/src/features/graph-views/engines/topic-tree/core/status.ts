/**
 * 主題樹卡片的學習狀態（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` D8）。引擎不 import 網站，所以
 * 這裡自己宣告一份；文字和網站 `lib/studyStatus.ts` 相同（`lib/studyStatus.test.ts` 檢查兩邊一致）。
 *
 * The study status of a topic tree card, declared here because the engine does not import the site.
 */

/** 學習狀態。A study status. */
export type TopicStudyStatus = 'new' | 'learning' | 'review' | 'suspended'

/** 狀態的文字。The label of each status. */
export const TOPIC_STATUS_LABELS: Readonly<Record<TopicStudyStatus, string>> = Object.freeze({
  new: '新卡',
  learning: '學習中',
  review: '複習',
  suspended: '暫停',
})

/**
 * 是不是認得的學習狀態（只認自己的鍵，`constructor` 等原型上的名字不算）。Whether a value is a known status.
 * @param value - 節點的 `status`。The node's status.
 * @returns 認得時為 true。True for a known status.
 */
export function isTopicStudyStatus(value: unknown): value is TopicStudyStatus {
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(TOPIC_STATUS_LABELS, value)
}
