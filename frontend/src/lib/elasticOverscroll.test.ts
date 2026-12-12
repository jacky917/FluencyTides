import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  AXIS_LOCK_DISTANCE,
  DEFAULT_MAX_PULL,
  createElasticOverscroll,
  nextPull,
  rubberBand,
  scrollEdges,
  touchAxis,
} from './elasticOverscroll'

describe('rubberBand', () => {
  it('grows ever slower and never reaches the limit', () => {
    const near = rubberBand(50, 200)
    const far = rubberBand(5000, 200)
    expect(near).toBeGreaterThan(0)
    expect(near).toBeLessThan(50)
    expect(far).toBeLessThan(200)
    expect(rubberBand(100, 200) - rubberBand(50, 200)).toBeLessThan(rubberBand(50, 200))
  })

  it('is symmetric and zero at rest', () => {
    expect(rubberBand(-80, 200)).toBeCloseTo(-rubberBand(80, 200))
    expect(rubberBand(0, 200)).toBe(0)
    expect(rubberBand(10, 0)).toBe(0)
  })
})

describe('scrollEdges', () => {
  it('detects the edges with a pixel of tolerance', () => {
    expect(scrollEdges({ scrollTop: 0, scrollHeight: 1000, clientHeight: 400 })).toEqual({ atTop: true, atBottom: false })
    expect(scrollEdges({ scrollTop: 599.5, scrollHeight: 1000, clientHeight: 400 })).toEqual({ atTop: false, atBottom: true })
    expect(scrollEdges({ scrollTop: 0, scrollHeight: 300, clientHeight: 400 })).toEqual({ atTop: true, atBottom: true })
  })
})

describe('nextPull', () => {
  const middle = { atTop: false, atBottom: false }
  const top = { atTop: true, atBottom: false }
  const bottom = { atTop: false, atBottom: true }

  it('only starts pulling past an edge', () => {
    expect(nextPull(0, 30, middle)).toBe(0)
    expect(nextPull(0, 30, top)).toBe(30)
    expect(nextPull(0, -30, top)).toBe(0)
    expect(nextPull(0, -30, bottom)).toBe(-30)
  })

  it('cancels a pull before scrolling the other way', () => {
    expect(nextPull(40, -10, middle)).toBe(30)
    expect(nextPull(40, -100, middle)).toBe(0)
    expect(nextPull(-40, 100, middle)).toBe(0)
  })
})

describe('touchAxis', () => {
  it('waits until the finger has moved far enough', () => {
    expect(touchAxis(AXIS_LOCK_DISTANCE - 1, -(AXIS_LOCK_DISTANCE - 1))).toBe('pending')
  })

  it('picks the direction that moved more; a tie counts as vertical', () => {
    expect(touchAxis(30, 12)).toBe('horizontal')
    expect(touchAxis(-30, -12)).toBe('horizontal')
    expect(touchAxis(5, 20)).toBe('vertical')
    expect(touchAxis(10, -10)).toBe('vertical')
  })
})

describe('createElasticOverscroll', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  const setup = (scrollHeight = 1000) => {
    vi.useFakeTimers()
    // 測試環境是 Node：控制器只用到 window.setTimeout / clearTimeout
    vi.stubGlobal('window', globalThis)
    const scroller = { scrollTop: 0, scrollHeight, clientHeight: 400 } as HTMLElement
    const content = { style: {} } as HTMLElement
    const onPull = vi.fn()
    const controller = createElasticOverscroll(scroller, content, { onPull })
    const offset = () => Number(/translate3d\(0, (-?[\d.]+)px/.exec(content.style.transform)?.[1] ?? 0)
    return { scroller, content, onPull, controller, offset }
  }

  // 內容不夠長、不能捲動（同時在頂端與底端）：往右滑時手指稍微上下偏一點，以前就會被當成拉動並取消原生手勢，
  // 手機的右滑返回上一頁因此失效
  it('never pulls or asks to cancel during a sideways swipe, even with vertical drift', () => {
    const { controller, offset } = setup(400)
    controller.touch('start', 500, 5)
    const cancels = [
      controller.touch('move', 502, 15),
      controller.touch('move', 506, 60),
      controller.touch('move', 520, 140),
    ]
    expect(cancels).toEqual([false, false, false])
    expect(offset()).toBe(0)
  })

  it('pulls a vertical drag once its direction is decided, counting the movement before that', () => {
    const { controller, offset } = setup()
    controller.touch('start', 100, 50)
    expect(controller.touch('move', 104, 51)).toBe(false)
    expect(offset()).toBe(0)
    expect(controller.touch('move', 140, 53)).toBe(true)
    expect(offset()).toBeCloseTo(rubberBand(40, DEFAULT_MAX_PULL))
  })

  it('treats a touch without x as vertical (older frames send only y)', () => {
    const { controller } = setup()
    controller.touch('start', 100)
    expect(controller.touch('move', 140)).toBe(true)
  })

  it('decides the direction again for each touch', () => {
    const { controller } = setup()
    controller.touch('start', 100, 0)
    controller.touch('move', 102, 40)
    controller.touch('end')
    controller.touch('start', 100, 0)
    expect(controller.touch('move', 140, 2)).toBe(true)
  })

  it('never moves the content past the limit, either way', () => {
    const { scroller, controller, offset } = setup()
    for (let i = 0; i < 50; i += 1) controller.wheel(-500)
    expect(offset()).toBeGreaterThan(0)
    expect(offset()).toBeLessThan(DEFAULT_MAX_PULL)

    vi.runAllTimers()
    scroller.scrollTop = 600
    for (let i = 0; i < 50; i += 1) controller.wheel(500)
    expect(offset()).toBeLessThan(0)
    expect(offset()).toBeGreaterThan(-DEFAULT_MAX_PULL)
  })

  it('reports the displacement for hints and springs back to zero', () => {
    const { content, onPull, controller } = setup()
    controller.wheel(-80)
    expect(onPull).toHaveBeenLastCalledWith(expect.any(Number), false)
    expect(onPull.mock.lastCall?.[0]).toBeGreaterThan(0)

    vi.advanceTimersByTime(200)
    expect(onPull).toHaveBeenLastCalledWith(0, true)
    expect(content.style.transform).toBe('')
  })

  it('ignores scrolling away from an edge', () => {
    const { onPull, controller } = setup()
    controller.wheel(80)
    expect(onPull).not.toHaveBeenCalled()
  })
})
