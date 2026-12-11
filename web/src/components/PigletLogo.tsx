/**
 * PigletLogo: the piggy-bank face (brand/render.py is the source; keep the shapes in sync).
 * Colored by --brand via currentColor. ``thinking`` adds the waddle animation.
 */
import { useId } from 'react'
import { cn } from '@/lib/utils'

export function PigletLogo({ size = 24, thinking = false, className }: {
  size?: number
  thinking?: boolean
  className?: string
}) {
  const mask = `piglet-cut-${useId().replace(/:/g, '')}`
  return (
    <svg width={size} height={size} viewBox="0 0 64 64" aria-hidden="true"
      className={cn('piglet-logo', thinking && 'is-thinking', className)}>
      <defs>
        {/* Replays brand/render.py's LAYERS: white keeps, black cuts, in paint order. */}
        <mask id={mask}>
          <rect width="64" height="64" fill="#fff" />
          <rect x="25.5" y="17.5" width="13" height="3.2" rx="1.6" fill="#000" />
          <circle cx="23.5" cy="31" r="2.4" fill="#000" />
          <circle cx="40.5" cy="31" r="2.4" fill="#000" />
          <rect x="20.5" y="34" width="23" height="16.3" rx="8.15" fill="#000" />
          <rect x="23" y="36.5" width="18" height="11.3" rx="5.65" fill="#fff" />
          <ellipse cx="28" cy="42.15" rx="1.9" ry="3" fill="#000" />
          <ellipse cx="36" cy="42.15" rx="1.9" ry="3" fill="#000" />
        </mask>
      </defs>
      <g fill="currentColor" mask={`url(#${mask})`}>
        <path d="M15.5 25 C13 19.5 13 15 15.5 13.2 C18.5 11.6 23.5 14 27.5 18.5 Z" />
        <path d="M48.5 25 C51 19.5 51 15 48.5 13.2 C45.5 11.6 40.5 14 36.5 18.5 Z" />
        <circle cx="32" cy="35" r="21" />
      </g>
    </svg>
  )
}
