// Home ↔ log, as one motion (screens/Home.tsx). Before the switch, `pigSnapshots` notes where each
// pig is drawn (`[data-pig-id]`, components/log/PiggyBanks.tsx) and keeps a copy of it; after it,
// `fly` moves things to where they are now. A pig drawn in both places flies there (a copy goes
// from the old spot to the new while the real one waits unseen underneath). A pig that's gone (home
// to the log, which has no pigs) lifts and fades where it was, and one that's new (back home) grows
// in. Everything marked `data-mode-enter` then fades up into place. The copies live on <body>,
// outside the app shell (whose transform would move them). Reduced motion: nothing moves.

const EASE = 'cubic-bezier(0.2, 0.9, 0.25, 1)'
const FLIGHT_MS = 420

export const reducedMotion = () => !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

export type PigSnapshot = { rect: DOMRect; copy: SVGElement }

export function pigSnapshots(root: HTMLElement): Map<string, PigSnapshot> {
  const out = new Map<string, PigSnapshot>()
  for (const el of root.querySelectorAll<SVGElement>('[data-pig-id]')) {
    const rect = el.getBoundingClientRect()
    if (!rect.width) continue
    const copy = el.cloneNode(true) as SVGElement
    copy.removeAttribute('data-pig-id')
    out.set(el.dataset.pigId!, { rect, copy })
  }
  return out
}

function pin(copy: SVGElement, r: DOMRect) {
  Object.assign(copy.style, {
    position: 'fixed', left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px`,
    margin: '0', zIndex: '50', pointerEvents: 'none', transformOrigin: '0 0', transition: 'none',
  })
  document.body.appendChild(copy)
}

/** Whether a rect is cut off by the nearest scrolling box around `el` (the strip's carousel). */
function hidden(el: Element, r: DOMRect): boolean {
  for (let p = el.parentElement; p; p = p.parentElement) {
    const o = getComputedStyle(p).overflowX
    if (o === 'auto' || o === 'scroll' || o === 'hidden') {
      const box = p.getBoundingClientRect()
      return r.left >= box.right - 4 || r.right <= box.left + 4
    }
  }
  return false
}

export function fly(root: HTMLElement, from: Map<string, PigSnapshot>): void {
  const opts = { duration: FLIGHT_MS, easing: EASE }
  const landed = new Set<string>()
  for (const el of root.querySelectorAll<SVGElement>('[data-pig-id]')) {
    const id = el.dataset.pigId!
    const b = el.getBoundingClientRect()
    if (!b.width) continue
    const was = from.get(id)
    if (!was) {  // new here: grows in
      el.animate([{ opacity: 0, transform: 'translateY(8px) scale(0.92)' }, { opacity: 1, transform: 'none' }],
        { ...opts, fill: 'backwards' })
      continue
    }
    landed.add(id)
    const a = was.rect
    const copy = el.cloneNode(true) as SVGElement
    copy.removeAttribute('data-pig-id')
    pin(copy, b)
    const s = a.width / b.width
    const fadeFrom = hidden(el, a) ? 0 : 1
    const fadeTo = hidden(el, b) ? 0 : 1
    el.style.opacity = '0'
    const anim = copy.animate([
      { transform: `translate(${a.left - b.left}px, ${a.top - b.top}px) scale(${s})`, opacity: fadeFrom },
      { transform: 'none', opacity: fadeTo },
    ], opts)
    const done = () => { el.style.opacity = ''; copy.remove() }
    anim.onfinish = done
    anim.oncancel = done
  }
  // Gone from here: each lifts a little and fades where it was.
  for (const [id, { rect, copy }] of from) {
    if (landed.has(id)) continue
    pin(copy, rect)
    const anim = copy.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(-14px) scale(0.94)' }],
      { duration: 280, easing: EASE })
    anim.onfinish = () => copy.remove()
    anim.oncancel = () => copy.remove()
  }
  root.querySelectorAll<HTMLElement>('[data-mode-enter]').forEach((el) => {
    el.animate([{ opacity: 0, transform: 'translateY(10px)' }, { opacity: 1, transform: 'none' }],
      { duration: 320, delay: 140, easing: EASE, fill: 'backwards' })
  })
}
