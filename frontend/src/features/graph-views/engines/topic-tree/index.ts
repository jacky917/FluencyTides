/**
 * 主題樹引擎的唯一公開入口（比照劇情流程圖 D7）：三語對話卡「卡片＋同名子牌組」的樹。模組內不 import 網站的
 * API、頁面、hooks、路由（ESLint `no-restricted-imports` 強制），顏色來自共用的圖主題。
 * The single public entry of the topic tree engine; it does not import the site and is coloured by the shared
 * graph theme.
 */

export { MIN_TEXT_PX, TopicTreeGraph, topicTooltip, treeColors } from './render/TopicTreeGraph'
export type { TopicTreeGraphProps } from './render/TopicTreeGraph'
export { CARDS_TOPIC_LIST_STYLE, DEFAULT_TOPIC_LIST_STYLE, TopicTreeList } from './render/TopicTreeList'
export type { TopicListStyle, TopicTreeListProps } from './render/TopicTreeList'
export { buildOutline, topicNodeId } from './core/outline'
export type { Outline, TopicOutlineItem } from './core/outline'
export {
  BADGE_HIT_WIDTH,
  LEVEL_GAP,
  NARROW_MAX_WIDTH,
  NARROW_SPACING,
  NODE_HEIGHT,
  NODE_WIDTH,
  ROOT_ID,
  ROW_GAP,
  WIDE_SPACING,
  badgeText,
  deckCrumbs,
  enterDeck,
  isFolded,
  isNarrowWidth,
  isOnBadge,
  layoutTree,
  linkEnd,
  nodeAt,
  tapAction,
  treeCamera,
} from './core/layout'
export type { TapAction, TreeCamera, TreeFraming, TreePosition, TreeSpacing } from './core/layout'
export { TOPIC_STATUS_LABELS, isTopicStudyStatus } from './core/status'
export type { TopicStudyStatus } from './core/status'
export type { TopicTreeData, TopicTreeLink, TopicTreeNode } from './core/types'
