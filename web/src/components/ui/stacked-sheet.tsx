// A sheet opened from inside another sheet (Invite, Delete account). It renders in the app shell
// (sheetRoot), but React still bubbles its events through the sheet that opened it, so touches
// stop at its overlay: dragging it moves it, never the sheet underneath. It has its own
// drag-to-dismiss and the settings font, which it no longer inherits.
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'
import { useSheetDrag } from '@/hooks/useSheetDrag'
import { SheetBody } from '@/components/ui/sheet-body'
import { sheetRoot } from '@/components/ui/sheet-root'

const stop = (e: React.SyntheticEvent) => e.stopPropagation()

export function StackedSheet({ title, onClose, locked = false, className, children }: {
  title: React.ReactNode
  onClose: () => void
  /** while something is in flight: no closing */
  locked?: boolean
  /** the body's layout and padding */
  className?: string
  children: React.ReactNode
}) {
  const drag = useSheetDrag(onClose)
  return createPortal(
    <div className="modal-overlay confirm-overlay" onClick={(e) => { stop(e); if (!locked) onClose() }}
      onTouchStart={stop} onTouchMove={stop} onTouchEnd={stop} onTouchCancel={stop}>
      <div className="modal settings" onClick={stop} {...(locked ? { ref: drag.ref } : drag)}>
        <div className="sheet-handle" />
        <div className="modal-header">
          <h2 className="modal-title">{title}</h2>
          <button className="modal-close" aria-label="Close" disabled={locked} onClick={onClose}><X className="size-4" /></button>
        </div>
        <SheetBody className={className}>{children}</SheetBody>
      </div>
    </div>,
    sheetRoot(),
  )
}
