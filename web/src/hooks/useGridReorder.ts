// Long-press a tile in a grid to pick it up, drag it to a new spot, release to drop (home's piggy
// banks, components/log/PiggyBanks.tsx). A small pointer/touch implementation, no library:
//
// - The press is the app's long-press (HOLD_MS, SLOP_PX from useLongPress): moving the finger
//   before it fires is a normal swipe and scrolls the page, and a short tap is a normal click.
//   On iOS the tick you feel comes from the system starting a text selection, as with messages
//   (useLongPress): tiles stay selectable on touch screens (no callout, an invisible highlight),
//   and when iOS starts selecting inside the pressed tile we clear it and lift the tile then. Our
//   timer is the fallback (a press on the pig drawing, other platforms) and runs a little later
//   for touch so the native path wins. While a tile is up, and just after it lands, nothing on the
//   page is selectable (html.reorder-lock), so iOS can't finish its selection or show Copy.
// - Picked up, the tile lifts (``data-lifted``, styles/piglet.css) and follows the finger; the
//   others slide into the order it would drop in. Nothing re-renders while dragging: transforms
//   are set on the tiles directly, against the slots measured at pickup (in content coordinates,
//   so the page can auto-scroll under the finger near the top or bottom edge).
// - On drop (or Escape, or a cancelled touch) everything settles in one FLIP motion: each tile's
//   on-screen rect is noted before the new order renders and it animates from there to its new
//   place. Any change of order animates the same way (keyboard moves, a failed save reverting).
// - Touch scrolling is stopped only once a tile is up (a non-passive touchmove listener).
// - Reduced motion: no lift or slide animation; tiles still follow the finger and land in place.
//
// Tiles are the grid's direct children carrying ``data-reorder-id``; ``bind(id)`` goes on the
// pressable element inside each one.
import { useCallback, useEffect, useLayoutEffect, useRef } from 'react'
import { HOLD_MS, SLOP_PX } from './useLongPress'
import { hapticTap } from '@/lib/haptics'
import { reducedMotion } from '@/lib/fly'

const LIFT = 1.06
const SETTLE_MS = 240
const EASE = 'cubic-bezier(0.2, 0.9, 0.25, 1)'
const EDGE_PX = 64     // auto-scroll when the finger is this close to the scroll area's top or bottom
const MAX_SPEED = 14   // px per frame at the very edge
const NATIVE_FIRST_MS = 150  // touch: the timer waits this much longer so iOS's selection (and its tick) lifts the tile first

type Slot = { x: number; y: number; w: number; h: number }
type Drag = {
  id: string; from: number; target: number; order: string[]
  slots: Slot[]; els: HTMLElement[]
  start: { x: number; y: number; scroll: number }
  at: { x: number; y: number }
  scroller: HTMLElement | null
  maxScroll: number
  bounds: { left: number; top: number; right: number; bottom: number }
  frame: number
}

const scrollerOf = (el: HTMLElement): HTMLElement | null => {
  for (let p = el.parentElement; p; p = p.parentElement) {
    const o = getComputedStyle(p).overflowY
    if ((o === 'auto' || o === 'scroll') && p.scrollHeight > p.clientHeight) return p
  }
  return null
}
const scrollTopOf = (s: HTMLElement | null) => s ? s.scrollTop : window.scrollY
const moved = (order: string[], id: string, to: number) => {
  const rest = order.filter((x) => x !== id)
  rest.splice(to, 0, id)
  return rest
}
const sameOrder = (a: string[], b: string[]) => a.length === b.length && a.every((x, i) => x === b[i])

export function useGridReorder({ ids, onReorder, enabled = true }: {
  ids: string[]
  /** the new order after a drop or a keyboard move (only called when it changed), and the tile moved */
  onReorder: (ids: string[], moved: string) => void
  enabled?: boolean
}) {
  const grid = useRef<HTMLElement | null>(null)
  const drag = useRef<Drag | null>(null)
  const press = useRef<{ id: string; x: number; y: number; timer: number; touch: boolean; el: HTMLElement | null } | null>(null)
  const swallowClick = useRef(false)
  const reorder = useRef(onReorder)
  reorder.current = onReorder
  const idsRef = useRef(ids)
  idsRef.current = ids
  const refocus = useRef<string | null>(null)

  const tiles = () => [...(grid.current?.querySelectorAll<HTMLElement>(':scope > [data-reorder-id]') ?? [])]
  const rects = () => new Map(tiles().map((el) => [el.dataset.reorderId!, el.getBoundingClientRect()]))

  // FLIP: where each tile is on screen right before an order change renders. Noted during render
  // (the DOM is still the old one then), used by the layout effect below once the new order is in.
  const key = ids.join(' ')
  const lastKey = useRef(key)
  const before = useRef<Map<string, DOMRect> | null>(null)
  if (key !== lastKey.current) {
    lastKey.current = key
    if (!before.current && grid.current) before.current = rects()
  }

  /** Clear drag styles and animate every tile from where it was (``from``) to where it is now. The
   *  lifted tile's shadow fades as it lands (a transition on the tile, styles/piglet.css). */
  const settle = useCallback((from: Map<string, DOMRect>, lifted: string | null) => {
    const els = tiles()
    for (const el of els) {
      el.style.transform = ''; el.style.transition = ''; el.style.willChange = ''
      el.removeAttribute('data-lifted')
    }
    grid.current?.removeAttribute('data-reordering')
    const still = reducedMotion()
    for (const el of els) {
      const id = el.dataset.reorderId!
      const isLifted = id === lifted
      const a = from.get(id)
      if (still || !a) { if (isLifted) el.style.zIndex = ''; continue }
      const b = el.getBoundingClientRect()
      if (!isLifted && Math.abs(a.left - b.left) < 1 && Math.abs(a.top - b.top) < 1) continue
      // From the old box's center (and, for the lifted tile, its scale) to the new one.
      const dx = a.left + a.width / 2 - (b.left + b.width / 2)
      const dy = a.top + a.height / 2 - (b.top + b.height / 2)
      const anim = el.animate([{ transform: `translate(${dx}px, ${dy}px) scale(${a.width / b.width})` }, { transform: 'none' }],
        { duration: SETTLE_MS, easing: EASE })
      if (isLifted) {
        const done = () => { el.style.zIndex = '' }
        anim.onfinish = done
        anim.oncancel = done
      }
    }
  }, [])

  const pendingLift = useRef<string | null>(null)
  useLayoutEffect(() => {
    const from = before.current
    if (!from) return
    before.current = null
    settle(from, pendingLift.current)
    pendingLift.current = null
    if (refocus.current) {
      grid.current?.querySelector<HTMLElement>(`[data-reorder-id="${CSS.escape(refocus.current)}"] [data-reorder-handle]`)?.focus()
      refocus.current = null
    }
  }, [key, settle])

  // ------------------------------------------------------------------ dragging --

  const layout = (d: Drag) => {
    const preview = moved(d.order, d.id, d.target)
    preview.forEach((id, j) => {
      if (id === d.id) return
      const k = d.order.indexOf(id)
      const el = d.els[k]!
      const a = d.slots[k]!, b = d.slots[j]!
      el.style.transform = j === k ? '' : `translate(${b.x - a.x}px, ${b.y - a.y}px)`
    })
  }

  const follow = (d: Drag) => {
    const scroll = scrollTopOf(d.scroller)
    const me = d.slots[d.from]!
    // Kept over the grid (give or take half a tile), so it can't stretch the page as it scrolls.
    const b = d.bounds
    const dx = Math.min(b.right - me.w / 2, Math.max(b.left - me.w / 2, me.x + d.at.x - d.start.x)) - me.x
    const dy = Math.min(b.bottom - me.h / 2, Math.max(b.top - me.h / 2, me.y + d.at.y + scroll - (d.start.y + d.start.scroll))) - me.y
    d.els[d.from]!.style.transform = `translate(${dx}px, ${dy}px) scale(${reducedMotion() ? 1 : LIFT})`
    const cx = me.x + me.w / 2 + dx, cy = me.y + me.h / 2 + dy
    let best = d.target, dist = Infinity
    d.slots.forEach((s, i) => {
      const dd = Math.hypot(s.x + s.w / 2 - cx, s.y + s.h / 2 - cy)
      if (dd < dist) { dist = dd; best = i }
    })
    if (best !== d.target) { d.target = best; layout(d) }
  }

  // Near the top or bottom of the scroll area, scroll (faster closer to the edge) and keep following.
  const autoScroll = () => {
    const d = drag.current
    if (!d) return
    const box = d.scroller ? d.scroller.getBoundingClientRect() : { top: 0, bottom: window.innerHeight }
    const up = d.at.y - box.top, down = box.bottom - d.at.y
    const speed = up < EDGE_PX ? -MAX_SPEED * (1 - Math.max(0, up) / EDGE_PX)
      : down < EDGE_PX ? MAX_SPEED * (1 - Math.max(0, down) / EDGE_PX) : 0
    const top = scrollTopOf(d.scroller)
    const next = Math.max(0, Math.min(d.maxScroll, top + speed))
    if (Math.abs(next - top) >= 1) {
      if (d.scroller) d.scroller.scrollTop = next
      else window.scrollTo(0, next)
      follow(d)
    }
    d.frame = requestAnimationFrame(autoScroll)
  }

  const pickUp = (id: string, x: number, y: number) => {
    const els = tiles()
    const order = els.map((el) => el.dataset.reorderId!)
    const from = order.indexOf(id)
    if (from < 0 || !grid.current) return
    const scroller = scrollerOf(grid.current)
    const scroll = scrollTopOf(scroller)
    const slots = els.map((el) => {
      const r = el.getBoundingClientRect()
      return { x: r.left, y: r.top + scroll, w: r.width, h: r.height }
    })
    swallowClick.current = true
    document.documentElement.classList.add('reorder-lock')
    document.getSelection()?.removeAllRanges()
    hapticTap()  // Android; on iOS the tick came from the selection that lifted it
    grid.current.setAttribute('data-reordering', '')
    for (const el of els) el.style.willChange = 'transform'
    els[from]!.setAttribute('data-lifted', '')
    els[from]!.style.zIndex = '30'
    const maxScroll = scroller ? scroller.scrollHeight - scroller.clientHeight
      : document.documentElement.scrollHeight - window.innerHeight
    const bounds = {
      left: Math.min(...slots.map((s) => s.x)), top: Math.min(...slots.map((s) => s.y)),
      right: Math.max(...slots.map((s) => s.x + s.w)), bottom: Math.max(...slots.map((s) => s.y + s.h)),
    }
    const d: Drag = { id, from, target: from, order, slots, els, start: { x, y, scroll }, at: { x, y }, scroller,
      maxScroll, bounds, frame: 0 }
    drag.current = d
    follow(d)
    d.frame = requestAnimationFrame(autoScroll)
  }

  const drop = (cancel = false) => {
    const d = drag.current
    if (!d) return
    drag.current = null
    cancelAnimationFrame(d.frame)
    const next = cancel ? d.order : moved(d.order, d.id, d.target)
    if (sameOrder(next, d.order)) {
      if (cancel) for (const el of d.els) if (el !== d.els[d.from]) el.style.transform = ''
      settle(rects(), d.id)
      return
    }
    before.current = rects()
    pendingLift.current = d.id
    reorder.current(next, d.id)
    // If the new order never renders (the parent ignored it), don't leave tiles where they were dragged.
    window.setTimeout(() => { if (before.current && pendingLift.current === d.id) { const f = before.current; before.current = null; pendingLift.current = null; settle(f, d.id) } }, 400)
  }

  const endPress = () => {
    if (press.current) window.clearTimeout(press.current.timer)
    press.current = null
  }

  const startPress = (id: string, x: number, y: number, touch: boolean, el: HTMLElement | null = null) => {
    endPress()
    swallowClick.current = false
    if (!enabled || drag.current) return
    const timer = window.setTimeout(() => {
      const p = press.current
      press.current = null
      if (p) pickUp(p.id, p.x, p.y)
    }, touch ? HOLD_MS + NATIVE_FIRST_MS : HOLD_MS)
    press.current = { id, x, y, timer, touch, el }
  }

  // The selection lock comes off a moment after the finger lifts: iOS may still try to finish its
  // selection gesture (handles, the Copy bar), so clear any selection now and shortly after.
  const unlock = () => {
    const clear = () => document.getSelection()?.removeAllRanges()
    clear()
    window.setTimeout(clear, 50)
    window.setTimeout(() => { clear(); document.documentElement.classList.remove('reorder-lock') }, 300)
  }

  const moveTo = (x: number, y: number) => {
    const p = press.current
    if (p && Math.hypot(x - p.x, y - p.y) > SLOP_PX) endPress()  // a swipe or a mouse drag: not ours
    const d = drag.current
    if (d) { d.at = { x, y }; follow(d) }
  }

  // Document-level listeners: touch (non-passive, so a lifted tile can stop the page scrolling),
  // mouse via pointer events, and Escape.
  useEffect(() => {
    const onTouchMove = (e: TouchEvent) => {
      const t = e.touches[0]
      if (!t || (!press.current && !drag.current)) return
      moveTo(t.clientX, t.clientY)
      if (drag.current && e.cancelable) e.preventDefault()
    }
    const onTouchEnd = (e: TouchEvent) => {
      endPress()
      if (!drag.current) return
      if (e.cancelable) e.preventDefault()  // no click after a drop
      drop()
      unlock()
    }
    // iOS's own long-press: a selection starting inside the pressed tile lifts it (and ticks).
    const onSelection = () => {
      const p = press.current
      const sel = document.getSelection()
      if (!p?.touch || !p.el || !sel || sel.isCollapsed || !sel.anchorNode || !p.el.contains(sel.anchorNode)) return
      sel.removeAllRanges()
      window.clearTimeout(p.timer)
      press.current = null
      pickUp(p.id, p.x, p.y)
    }
    const onPointerMove = (e: PointerEvent) => { if (e.pointerType !== 'touch') moveTo(e.clientX, e.clientY) }
    const onPointerUp = (e: PointerEvent) => {
      if (e.pointerType === 'touch') return
      endPress()
      if (drag.current) { drop(); unlock() }
    }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && drag.current) { e.preventDefault(); drop(true) } }
    const onAway = () => { endPress(); if (drag.current) { drop(true); unlock() } }
    const onVisibility = () => { if (document.hidden) onAway() }
    document.addEventListener('selectionchange', onSelection)
    document.addEventListener('touchmove', onTouchMove, { passive: false })
    document.addEventListener('touchend', onTouchEnd, { passive: false })
    document.addEventListener('touchcancel', onTouchEnd, { passive: false })
    window.addEventListener('pointermove', onPointerMove)
    window.addEventListener('pointerup', onPointerUp)
    window.addEventListener('pointercancel', onPointerUp)
    window.addEventListener('keydown', onKey)
    window.addEventListener('blur', onAway)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      document.removeEventListener('selectionchange', onSelection)
      document.removeEventListener('touchmove', onTouchMove)
      document.removeEventListener('touchend', onTouchEnd)
      document.removeEventListener('touchcancel', onTouchEnd)
      window.removeEventListener('pointermove', onPointerMove)
      window.removeEventListener('pointerup', onPointerUp)
      window.removeEventListener('pointercancel', onPointerUp)
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('blur', onAway)
      document.removeEventListener('visibilitychange', onVisibility)
      endPress()
      const d = drag.current
      if (d) { cancelAnimationFrame(d.frame); drag.current = null }
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  /** Move a tile one place earlier (-1) or later (+1): the keyboard and the pig sheet's buttons. */
  const step = useCallback((id: string, dir: -1 | 1, focus = false) => {
    const order = idsRef.current
    const i = order.indexOf(id)
    const j = i + dir
    if (i < 0 || j < 0 || j >= order.length) return false
    if (focus) refocus.current = id
    reorder.current(moved(order, id, j), id)
    return true
  }, [])

  const bind = (id: string) => ({
    'data-reorder-handle': '',
    onTouchStart: (e: React.TouchEvent<HTMLElement>) => { const t = e.touches[0]; if (t && e.touches.length === 1) startPress(id, t.clientX, t.clientY, true, e.currentTarget) },
    onPointerDown: (e: React.PointerEvent) => { if (e.pointerType !== 'touch' && e.button === 0) startPress(id, e.clientX, e.clientY, false) },
    // Android's long-press menu (and the browser's own drag of the element) would steal the press.
    onContextMenu: (e: React.MouseEvent) => { if (press.current || drag.current) e.preventDefault() },
    onDragStart: (e: React.DragEvent) => e.preventDefault(),
    // A press that lifted a tile isn't a tap.
    onClickCapture: (e: React.MouseEvent) => {
      if (swallowClick.current) { swallowClick.current = false; e.preventDefault(); e.stopPropagation() }
    },
    // Alt + arrows move the focused tile.
    onKeyDown: (e: React.KeyboardEvent) => {
      if (!e.altKey || !enabled) return
      const dir = e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : 0
      if (dir && step(id, dir, true)) e.preventDefault()
    },
  })

  return { grid, bind, step }
}
