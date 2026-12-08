/**
 * 卡面外框的策略：網頁顯示卡面時，要不要拿掉重複的一層卡片框，讓內容多一點顯示空間。只影響網頁，Anki 本身照舊。
 *
 * 卡面文件的 `<body>` 帶著 Anki 的 `card` class（`ankiFrame.ts` 的 `buildCardDocument`），模板裡又各自包了一層
 * `<div class="card …">`（大師卡是 `.glass-card`、Notion 卡是 `.card-container`）。模板的 `.card` 樣式兩層都會
 * 套到，於是外距、內距、邊框疊了兩次（2026-12-08 實測：手機每邊 16〜50px、電腦 45〜56px）。
 *
 * - 單一框：看得到的內容都在模板那一層框裡（所有正面、大部分背面）。拿掉最外層 `body.card` 的框，只留模板的。
 * - 框外有內容：背面是「正面整張卡 → 分隔線 → 答案區塊」，答案區塊在模板的框外面，靠最外層當它的框（AI 問答、
 *   日文語境、兩種大師卡、跟讀拆解、對話卡、三語對話卡的背面）。這時拿掉最外層會讓答案區塊跑到框外，所以改為
 *   保留最外層、拿掉裡面正面那層框（大師卡背面因此少了玻璃外觀）。
 *
 * The card-frame strategy: whether the web drops one of the two nested card frames. Anki itself is unaffected.
 */

/** 目錄的一項：代號、標題與說明（設定頁顯示）。A catalogue entry. */
interface CatalogueEntry {
  readonly id: string
  readonly label: string
  readonly description: string
}

/** 所有策略，依設定頁的顯示順序。The strategies, in display order. */
export const CARD_LAYER_STRATEGIES = [
  { id: 'none', label: '不修改', description: '和 Anki 一樣，保留兩層框' },
  {
    id: 'single',
    label: '只改單層的',
    description: '內容都在同一個框裡時拿掉最外層；框外還有內容的背面維持原樣',
  },
  {
    id: 'smart',
    label: '智慧規則',
    description: '每張卡面都只留一層框；框外還有內容的背面改拿掉裡面那層（兩種大師卡的背面會少掉玻璃外觀）',
  },
] as const satisfies readonly CatalogueEntry[]

/** 策略代號。Strategy identifiers. */
export type CardLayerStrategy = (typeof CARD_LAYER_STRATEGIES)[number]['id']

/** 預設策略：不修改。The default: leave the frames as they are. */
export const DEFAULT_CARD_LAYER_STRATEGY: CardLayerStrategy = 'none'

/**
 * 存下來的值整理成策略：不認得的（沒存、壞掉、舊值）一律當預設。Normalizes a stored value.
 * @param raw - 存下來的值。The stored value.
 * @returns 策略。The strategy.
 */
export function parseCardLayerStrategy(raw: unknown): CardLayerStrategy {
  return CARD_LAYER_STRATEGIES.some((option: CatalogueEntry) => option.id === raw)
    ? (raw as CardLayerStrategy)
    : DEFAULT_CARD_LAYER_STRATEGY
}

/** `<body>` 底下的一個直接子節點（給 {@link classifyCardLayers}）。A direct child of the body. */
export type LayerChild =
  | { readonly kind: 'text'; readonly text: string }
  | {
      readonly kind: 'element'
      /** 小寫的標籤名。Lower-case tag name. */
      readonly tag: string
      readonly classes: readonly string[]
      /** 算出來的 `display` 是 `none`。Whether its computed display is none. */
      readonly hidden: boolean
    }

/** {@link classifyCardLayers} 的結果：要拿掉哪一層，`index` 是模板那層框在子節點中的位置。Which layer to drop. */
export interface LayerDecision {
  /** `outer`：單一框，拿掉最外層；`inner`：框外有內容，拿掉模板那層。Which layer to drop. */
  readonly layer: 'outer' | 'inner'
  readonly index: number
}

/**
 * 判斷卡面的兩層框要拿掉哪一層。看得到的第一個子節點必須是模板的卡片框（`div` 帶 `card`、`glass-card`、
 * `card-container` 或 `pp-back`），否則不動；看得到的只有它時拿掉最外層，後面還有別的（分隔線、答案區塊、音效按鈕、文字）時
 * 拿掉它。看不到的不算：`script`、`style` 等、`display: none` 的隱藏欄位、只有空白的文字。
 *
 * 這個函式會以原始碼嵌進卡面文件執行（{@link cardLayerScript}），所以必須自給自足：不引用外面的任何東西。
 *
 * Decides which of the two frames to drop. Embedded into the card document as source, so it must be
 * self-contained.
 * @param children - `<body>` 的直接子節點，依文件順序。The body's direct children, in order.
 * @returns 決定；不必動時為 null。The decision, or null to leave the face alone.
 */
export function classifyCardLayers(children: readonly LayerChild[]): LayerDecision | null {
  // 人脈卡的背面是正面包在 .pp-back 裡（它自己沒有框，裡面的 .card 才有）
  const wrappers = ['card', 'glass-card', 'card-container', 'pp-back']
  const invisibleTags = ['script', 'style', 'template', 'link', 'meta', 'br']
  const visible: number[] = []
  children.forEach((child, index) => {
    if (child.kind === 'text') {
      if (child.text.trim() !== '') visible.push(index)
    } else if (!child.hidden && !invisibleTags.includes(child.tag)) {
      visible.push(index)
    }
  })
  if (visible.length === 0) return null
  const first = children[visible[0]]
  const isWrapper =
    first.kind === 'element' && first.tag === 'div' && first.classes.some((name) => wrappers.includes(name))
  if (!isWrapper) return null
  return { layer: visible.length === 1 ? 'outer' : 'inner', index: visible[0] }
}

/** 標在 `<html>` 上、表示拿掉最外層的 class。Marks a face whose outer frame is dropped. */
export const FLAT_OUTER_CLASS = 'ft-flat-outer'

/** 標在模板那層框上、表示拿掉它的屬性。Marks the template frame being dropped. */
export const FLAT_INNER_ATTR = 'data-ft-flat'

/**
 * 拿掉一層框的樣式。選擇器比模板的 `.card`、`.glass-card` 更具體（含手機版的 media query），不必用 `!important`。
 * 背景只在拿掉模板那層時清掉：最外層的背景就是整個卡面的底色。
 * The styles that drop a frame; more specific than the templates' own rules.
 */
export const CARD_LAYER_STYLE = [
  `html.${FLAT_OUTER_CLASS} body.card{margin:0;padding:0;max-width:none;border:0;border-radius:0;box-shadow:none}`,
  `html body.card>[${FLAT_INNER_ATTR}]{margin:0;padding:0;max-width:none;border:0;border-radius:0;box-shadow:none;` +
    'background:transparent;-webkit-backdrop-filter:none;backdrop-filter:none}',
].join('\n')

/**
 * 卡面文件裡執行判斷的腳本：放在卡片內容之後，畫面第一次畫出來之前就標好，不會先看到兩層框再跳成一層。
 * 模板的樣式已經在前面載入，`display: none` 的判斷才準。
 * The in-frame script that applies {@link classifyCardLayers}; placed after the face so nothing jumps.
 * @param strategy - 策略；`none` 時不需要這段腳本。The strategy.
 * @returns 腳本原始碼（不含 `<script>` 標籤）。The script source.
 */
export function cardLayerScript(strategy: Exclude<CardLayerStrategy, 'none'>): string {
  return `(function () {
  var classify = ${classifyCardLayers.toString()};
  var nodes = Array.prototype.slice.call(document.body.childNodes).filter(function (node) {
    return node.nodeType === 1 || node.nodeType === 3;
  });
  var children = nodes.map(function (node) {
    return node.nodeType === 3
      ? { kind: 'text', text: node.textContent || '' }
      : { kind: 'element', tag: node.tagName.toLowerCase(), classes: Array.prototype.slice.call(node.classList),
          hidden: window.getComputedStyle(node).display === 'none' };
  });
  var decision = classify(children);
  if (!decision) return;
  if (decision.layer === 'outer') document.documentElement.classList.add(${JSON.stringify(FLAT_OUTER_CLASS)});
  else if (${JSON.stringify(strategy)} === 'smart') nodes[decision.index].setAttribute(${JSON.stringify(FLAT_INNER_ATTR)}, '');
})();`
}
