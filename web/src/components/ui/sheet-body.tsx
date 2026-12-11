// A sheet's scrolling body that animates to its content's height, so loading data or showing an
// error grows or shrinks the sheet smoothly instead of snapping. The sheet's max-height still
// caps it (the body shrinks and scrolls). A change that arrives at once (data loaded) eases over
// 300 ms; one that is already animating (a Collapse opening inside) is followed frame by frame,
// so the two don't fight.
import { useLayoutEffect, useRef, useState } from 'react'
import { cn } from '@/lib/utils'

const FOLLOW_MS = 80  // resizes closer together than this are an animation in progress

export function SheetBody({ className, bodyClassName, children }: {
  /** the content's layout and padding (measured) */
  className?: string
  /** extra classes on the scrolling element, e.g. "settings" or "selectable" */
  bodyClassName?: string
  children: React.ReactNode
}) {
  const inner = useRef<HTMLDivElement>(null)
  const [height, setHeight] = useState<number | null>(null)
  const [follow, setFollow] = useState(false)
  const last = useRef(0)
  useLayoutEffect(() => {
    const el = inner.current
    if (!el) return
    const ro = new ResizeObserver(() => {
      const now = performance.now()
      setFollow(now - last.current < FOLLOW_MS)
      last.current = now
      setHeight(el.offsetHeight)
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  return (
    <div className={cn('modal-body overflow-y-auto motion-reduce:transition-none', !follow && 'transition-[height] duration-300 ease-[cubic-bezier(.2,.8,.2,1)]', bodyClassName)}
      // Not flex: 1 (a 0 basis would ignore the height); it may shrink to fit the sheet.
      style={{ flex: '0 1 auto', height: height ?? undefined }}>
      <div ref={inner} className={className}>{children}</div>
    </div>
  )
}
