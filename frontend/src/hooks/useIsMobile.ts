import { useEffect, useState } from 'react'

/** 小於這個寬度視為手機（與 Tailwind `md` 一致）。Below this width counts as mobile (Tailwind `md`). */
const MOBILE_BREAKPOINT = 768

/**
 * 視窗是否比斷點窄（預設 `md`）；視窗大小改變時更新。
 * Whether the viewport is narrower than a breakpoint (`md` by default), updated on resize.
 * @param breakpoint - 斷點寬度（px），例 640 是 Tailwind `sm`。The breakpoint width in px.
 * @returns 是否比斷點窄。Whether the viewport is narrower.
 */
export function useIsMobile(breakpoint: number = MOBILE_BREAKPOINT): boolean {
  const query = `(max-width: ${breakpoint - 1}px)`
  const [isMobile, setIsMobile] = useState(() => typeof window !== 'undefined' && window.matchMedia(query).matches)

  useEffect(() => {
    const media = window.matchMedia(query)
    const onChange = () => setIsMobile(media.matches)
    onChange()
    media.addEventListener('change', onChange)
    return () => media.removeEventListener('change', onChange)
  }, [query])

  return isMobile
}
