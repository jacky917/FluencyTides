import { describe, expect, it } from 'vitest'
import {
  CARD_LAYER_STRATEGIES,
  DEFAULT_CARD_LAYER_STRATEGY,
  FLAT_INNER_ATTR,
  FLAT_OUTER_CLASS,
  cardLayerScript,
  classifyCardLayers,
  parseCardLayerStrategy,
  type LayerChild,
} from './cardLayers'

const div = (classes: string[] = [], hidden = false): LayerChild => ({ kind: 'element', tag: 'div', classes, hidden })
const tag = (name: string, hidden = false): LayerChild => ({ kind: 'element', tag: name, classes: [], hidden })
const text = (value: string): LayerChild => ({ kind: 'text', text: value })

describe('parseCardLayerStrategy', () => {
  it('keeps a known strategy', () => {
    for (const { id } of CARD_LAYER_STRATEGIES) expect(parseCardLayerStrategy(id)).toBe(id)
  })

  it('falls back to leaving the frames alone for anything else', () => {
    expect(DEFAULT_CARD_LAYER_STRATEGY).toBe('none')
    for (const raw of [null, undefined, '', 'SMART', 3, {}]) expect(parseCardLayerStrategy(raw)).toBe('none')
  })
})

describe('classifyCardLayers', () => {
  it('drops the outer frame when everything visible is in the template frame', () => {
    // 正面：模板的框 + 隱藏欄位 + 腳本，Anki 渲染時前面還有 <style>
    const face = [tag('style'), text('\n'), div(['card', 'front-card']), div([], true), tag('script')]
    expect(classifyCardLayers(face)).toEqual({ layer: 'outer', index: 2 })
  })

  it('recognises the glass and container frames too', () => {
    expect(classifyCardLayers([div(['glass-card'])])).toEqual({ layer: 'outer', index: 0 })
    expect(classifyCardLayers([div(['card-container', 'back-card'])])).toEqual({ layer: 'outer', index: 0 })
    // 人脈卡背面：正面包在 .pp-back 裡
    expect(classifyCardLayers([div(['pp-back'])])).toEqual({ layer: 'outer', index: 0 })
  })

  it('drops the template frame when content sits outside it, as on FrontSide backs', () => {
    // 背面：{{FrontSide}}（模板的框）→ 分隔線 → 答案區塊
    const back = [div(['card', 'front-card']), text('\n\n'), tag('hr'), div(['section']), div([], true)]
    expect(classifyCardLayers(back)).toEqual({ layer: 'inner', index: 0 })
  })

  it('counts loose text and sound buttons as content outside the frame', () => {
    expect(classifyCardLayers([div(['card']), text(' 補充 ')])?.layer).toBe('inner')
    expect(classifyCardLayers([div(['card']), tag('a')])?.layer).toBe('inner')
  })

  it('ignores line breaks between the frame and hidden fields', () => {
    expect(classifyCardLayers([div(['card']), tag('br'), div([], true)])?.layer).toBe('outer')
  })

  it('leaves a face alone when it does not start with a template frame', () => {
    expect(classifyCardLayers([])).toBeNull()
    expect(classifyCardLayers([div([], true), tag('script')])).toBeNull()
    expect(classifyCardLayers([text('純文字'), div(['card'])])).toBeNull()
    expect(classifyCardLayers([div(['section']), div(['card'])])).toBeNull()
    // 只有 div 算：模板的框不會是其他標籤
    expect(classifyCardLayers([{ kind: 'element', tag: 'section', classes: ['card'], hidden: false }])).toBeNull()
  })
})

/** 假的 DOM 節點：只有腳本用到的部分。A fake DOM node. */
interface FakeNode {
  nodeType: number
  textContent?: string
  tagName?: string
  classList?: string[]
  display?: string
  attributes: Record<string, string>
  setAttribute: (name: string, value: string) => void
}

const element = (tagName: string, classes: string[] = [], display = 'block'): FakeNode => {
  const node: FakeNode = {
    nodeType: 1,
    tagName: tagName.toUpperCase(),
    classList: classes,
    display,
    attributes: {},
    setAttribute: (name, value) => {
      node.attributes[name] = value
    },
  }
  return node
}
const textNode = (value: string): FakeNode => ({ nodeType: 3, textContent: value, attributes: {}, setAttribute: () => {} })
const comment = (): FakeNode => ({ nodeType: 8, attributes: {}, setAttribute: () => {} })

/** 用假的 document 執行卡面裡的腳本。Runs the in-frame script against a fake document. */
function runScript(strategy: 'single' | 'smart', children: FakeNode[]) {
  const htmlClasses = new Set<string>()
  const document = {
    body: { childNodes: children },
    documentElement: { classList: { add: (name: string) => htmlClasses.add(name) } },
  }
  const window = { getComputedStyle: (node: FakeNode) => ({ display: node.display }) }
  new Function('document', 'window', cardLayerScript(strategy))(document, window)
  return htmlClasses
}

describe('cardLayerScript', () => {
  it('marks the page for dropping the outer frame, with either strategy', () => {
    for (const strategy of ['single', 'smart'] as const) {
      const children = [comment(), element('div', ['card', 'front-card']), element('div', [], 'none')]
      expect(runScript(strategy, children).has(FLAT_OUTER_CLASS)).toBe(true)
    }
  })

  it('marks the template frame only with the smart strategy', () => {
    const back = () => [element('div', ['glass-card']), textNode('\n'), element('hr'), element('div', ['section'])]
    const smart = back()
    expect(runScript('smart', smart).size).toBe(0)
    expect(smart[0].attributes).toHaveProperty(FLAT_INNER_ATTR)

    const single = back()
    expect(runScript('single', single).size).toBe(0)
    expect(single[0].attributes).not.toHaveProperty(FLAT_INNER_ATTR)
  })

  it('leaves an unrecognised face alone', () => {
    const children = [element('p'), element('div', ['card'])]
    expect(runScript('smart', children).size).toBe(0)
    expect(children[1].attributes).toEqual({})
  })
})
