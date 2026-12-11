import { useEffect, useState } from 'react'

/** Laptop and desktop widths: the conversation sits beside home and sheets open as centered
 *  modals (styles/piglet.css uses the same 1024px). Phones and small tablets keep one screen. */
export const DESKTOP = '(min-width: 1024px)'

export function useDesktop(): boolean {
  const [on, setOn] = useState(() => typeof window !== 'undefined' && !!window.matchMedia?.(DESKTOP).matches)
  useEffect(() => {
    const m = window.matchMedia?.(DESKTOP)
    if (!m) return
    const change = () => setOn(m.matches)
    m.addEventListener('change', change)
    return () => m.removeEventListener('change', change)
  }, [])
  return on
}
