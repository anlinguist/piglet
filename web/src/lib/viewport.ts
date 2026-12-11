// Keep the app inside the *visual* viewport. iOS doesn't resize the page when the
// keyboard opens; it shrinks and shifts the visual viewport instead. The app shell is a
// fixed frame sized and offset to match (--vv-h, --vv-top), so the header stays visible
// and the composer sits right on the keyboard. We only follow iOS here, never scroll
// the page ourselves (fighting its keyboard scrolling breaks the layout).
//
// Keyboard detection compares the visual viewport with the tallest it has been (the
// full screen), not window.innerHeight: iOS Home Screen apps shrink innerHeight with the
// keyboard too (observed: innerHeight 481 = visual height, full 894).
// Sets html.kb-open so the composer drops its home-indicator padding.
export function trackKeyboard(): void {
  const vv = window.visualViewport
  if (!vv) return
  const root = document.documentElement
  let full = Math.max(vv.height, window.innerHeight)
  let frame = 0
  const update = () => {
    cancelAnimationFrame(frame)
    frame = requestAnimationFrame(() => {
      if (vv.height > full) full = vv.height
      const keyboard = full - vv.height > 120
      root.style.setProperty('--vv-h', `${vv.height}px`)
      root.style.setProperty('--vv-top', `${vv.offsetTop}px`)
      root.classList.toggle('kb-open', keyboard)
    })
  }
  vv.addEventListener('resize', update)
  vv.addEventListener('resize', revealFocused)
  vv.addEventListener('scroll', update)
  window.addEventListener('orientationchange', () => { full = 0; update() })
  update()
}

// When the keyboard opens over a field in a sheet, scroll the sheet's own body (never the
// page) so the field sits just above the keyboard.
function revealFocused(): void {
  requestAnimationFrame(() => {
    const el = document.activeElement as HTMLElement | null
    if (!el?.matches('input, textarea')) return
    const body = el.closest('.modal-body') as HTMLElement | null
    if (!body) return
    const box = body.getBoundingClientRect()
    const r = el.getBoundingClientRect()
    if (r.bottom > box.bottom - 12) body.scrollTop += r.bottom - box.bottom + 12
    else if (r.top < box.top + 12) body.scrollTop -= box.top + 12 - r.top
  })
}

// The app doesn't zoom: no pinch (Safari's gesture events; index.html's user-scalable=no covers
// the Home Screen app and piglet.css's touch-action the rest) and no double-tap zoom.
export function preventZoom(): void {
  for (const type of ['gesturestart', 'gesturechange', 'gestureend']) {
    document.addEventListener(type, (e) => e.preventDefault(), { passive: false })
  }
}
