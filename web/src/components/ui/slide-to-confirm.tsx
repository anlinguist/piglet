// Slide to confirm, for actions that can't be undone (deleting your account or a space).
import { useRef, useState } from 'react'
import { ChevronsRight } from 'lucide-react'
import { cn } from '@/lib/utils'

/** A track with a knob: drag it to the end to confirm; let go early and it slides back. */
export function SlideToConfirm({ label, busyLabel, busy, onConfirm }: {
  label: string; busyLabel: string; busy: boolean; onConfirm: () => void
}) {
  const track = useRef<HTMLDivElement>(null)
  const drag = useRef<{ startX: number; max: number } | null>(null)
  const [x, setX] = useState(0)
  const [done, setDone] = useState(false)
  const KNOB = 48, PAD = 4

  const down = (e: React.PointerEvent) => {
    if (done || !track.current) return
    e.currentTarget.setPointerCapture(e.pointerId)
    drag.current = { startX: e.clientX - x, max: track.current.clientWidth - KNOB - PAD * 2 }
  }
  const move = (e: React.PointerEvent) => {
    const d = drag.current
    if (d) setX(Math.min(d.max, Math.max(0, e.clientX - d.startX)))
  }
  const up = () => {
    const d = drag.current
    drag.current = null
    if (!d) return
    if (x >= d.max * 0.92) { setX(d.max); setDone(true); onConfirm() }
    else setX(0)
  }
  const dragging = drag.current !== null
  const max = track.current ? track.current.clientWidth - KNOB - PAD * 2 : 1
  return (
    <div ref={track} className="relative mt-1 h-14 select-none overflow-hidden rounded-full bg-(--danger-subtle)"
      role="slider" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round((x / max) * 100)}
      tabIndex={0} onKeyDown={(e) => { if (!done && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); setDone(true); onConfirm() } }}>
      <div className="absolute inset-y-0 left-0 rounded-full bg-(--danger)/25" style={{ width: x + KNOB + PAD * 2 }} />
      <span className={cn('absolute inset-0 flex items-center justify-center pl-10 text-[0.8824rem] font-medium text-(--danger) transition-opacity',
        !busy && x > 0 && 'opacity-40')}>
        {busy ? busyLabel : label}
      </span>
      {/* Its touches stay here, so sliding it never drags the sheet. */}
      <div onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}
        onTouchStart={(e) => e.stopPropagation()} onTouchMove={(e) => e.stopPropagation()}
        className={cn('absolute top-1 left-1 flex size-12 cursor-grab touch-none items-center justify-center rounded-full bg-(--danger) text-white shadow-md active:cursor-grabbing',
          !dragging && 'transition-transform duration-300 ease-[cubic-bezier(.2,.8,.2,1)]')}
        style={{ transform: `translateX(${x}px)` }}>
        <ChevronsRight className="size-5" />
      </div>
    </div>
  )
}
