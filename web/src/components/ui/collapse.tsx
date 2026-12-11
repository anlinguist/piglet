// Opens and closes its children with an animation (height and fade) instead of a snap. Every
// expand/collapse in the app uses it. Height animates through CSS grid rows (0fr <-> 1fr), so
// content of any size works without measuring.
import { cn } from '@/lib/utils'

export function Collapse({ open, children, className }: { open: boolean; children: React.ReactNode; className?: string }) {
  return (
    <div aria-hidden={!open} inert={!open}
      className={cn('grid transition-[grid-template-rows,opacity] duration-250 ease-[cubic-bezier(.2,.8,.2,1)] motion-reduce:transition-none',
        open ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0', className)}>
      <div className="min-h-0 overflow-hidden">{children}</div>
    </div>
  )
}
