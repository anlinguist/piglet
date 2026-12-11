// Tables and charts Piglet shows with show_transactions / show_spending / show_recurring, and the
// "Remembered" card when it saves a memory. The server builds every value and the title from the
// database (agent_tools.py), so this file only draws.
// Phone-first: two-column rows (what + when/where, amount; flex, so the name takes the room
// the amount doesn't) instead of five cramped columns, and horizontal bars with the amount in text beside each one.
import { useState } from 'react'
import { BarChart3, Bookmark, Receipt, Repeat } from 'lucide-react'
import type { DisplayCard as Card } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { cn } from '@/lib/utils'
import { Collapse } from '@/components/ui/collapse'

const COLLAPSED = 8

function day(s: string): string {
  return new Date(`${s}T12:00:00`).toLocaleDateString([], { month: 'short', day: 'numeric' })
}

const CADENCE = { weekly: 'Weekly', biweekly: 'Every 2 weeks', monthly: 'Monthly', yearly: 'Yearly' } as const

function month(s: string): string {
  return new Date(`${s}-15T12:00:00`).toLocaleDateString([], { month: 'short', year: 'numeric' })
}

/** Sum per currency; null when the rows mix currencies (no honest single total). */
function total<R extends { currency: string }>(rows: R[], value: (r: R) => number): { minor: number; currency: string } | null {
  const cur = rows[0]?.currency
  if (!cur || rows.some((r) => r.currency !== cur)) return null
  return { minor: rows.reduce((s, r) => s + value(r), 0), currency: cur }
}

function Shell({ icon, title, subtitle, children, hidden, onMore }: {
  icon: React.ReactNode; title: string; subtitle: string | null; children: React.ReactNode
  hidden: number; onMore: () => void
}) {
  return (
    <div className="w-full max-w-[92%] overflow-hidden rounded-xl border border-border bg-(--bg-surface) font-(family-name:--font) tracking-normal shadow-sm">
      <div className="flex items-start gap-2 px-3 pt-2.5 pb-1.5">
        <span className="mt-0.5 shrink-0 text-(--accent)">{icon}</span>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium leading-snug">{title}</p>
          {subtitle && <p className="text-[0.7059rem] text-muted-foreground">{subtitle}</p>}
        </div>
      </div>
      {children}
      {hidden > 0 && (
        <button onClick={onMore} className="w-full border-t border-border/60 px-3 py-2 text-left text-[0.7059rem] font-medium text-(--accent)">
          Show {hidden} more
        </button>
      )}
    </div>
  )
}

export function DisplayCard({ card }: { card: Card }) {
  const [all, setAll] = useState(false)
  if (card.type === 'memory') {
    return (
      <Shell icon={<Bookmark className="size-4" />} title={`Remembered: ${card.text}`}
        subtitle={`${card.shared ? 'For everyone in the space' : 'Just for you'} · forget it in Settings`}
        hidden={0} onMore={() => {}}>{null}</Shell>
    )
  }
  if (card.type === 'recurring') {
    const rows = all ? card.rows : card.rows.slice(0, COLLAPSED)  // for the "Show N more" count
    const active = card.rows.filter((r) => !r.stale).length
    return (
      <Shell icon={<Repeat className="size-4" />} title={card.title}
        subtitle={card.rows.length ? `${active} active · about ${fmtMoney(card.monthlyMinor, card.currency, { whole: true })} a month`
          : 'Nothing recurring found yet.'}
        hidden={card.rows.length - rows.length} onMore={() => setAll(true)}>
        {card.rows.length > 0 && (
          <div className="border-t border-border/60 text-[0.7647rem]">
              <Rows items={card.rows} all={all} render={(r) => (
                <div key={r.id} className={cn('flex items-start gap-2 border-b border-border/40 last:border-0', r.stale && 'opacity-60')}>
                  <div className="min-w-0 flex-1 py-1.5 pl-3">
                    <p className="truncate font-medium">{r.merchant}</p>
                    <p className="truncate text-[0.6471rem] text-muted-foreground">
                      {r.paidBack ? 'Paid back by work · ' : ''}{CADENCE[r.cadence]} · {r.stale ? 'No recent charge' : r.next ? `Next ${day(r.next)}` : ''} · {r.account}
                    </p>
                  </div>
                  <div className="shrink-0 whitespace-nowrap py-1.5 pr-3 text-right">
                    <span className="tabular-nums">{r.variable ? '~' : ''}{fmtMoney(r.amountMinor, r.currency)}</span>
                    {r.previousMinor != null && (
                      <p className={cn('text-[0.5882rem] tabular-nums', r.amountMinor > r.previousMinor ? 'text-(--danger)' : 'text-(--success)')}>
                        {r.amountMinor > r.previousMinor ? 'up' : 'down'} from {fmtMoney(r.previousMinor, r.currency)}
                      </p>
                    )}
                  </div>
                </div>
              )} />
          </div>
        )}
      </Shell>
    )
  }
  if (card.type === 'transactions') {
    const rows = all ? card.rows : card.rows.slice(0, COLLAPSED)  // for the "Show N more" count
    const out = total(card.rows, (r) => Math.min(0, r.amountMinor))
    const inn = total(card.rows, (r) => Math.max(0, r.amountMinor))
    const n = card.rows.length
    const subtitle = [
      `${n}${card.more ? '+' : ''} transaction${n === 1 ? '' : 's'}`,
      out && out.minor ? `${fmtMoney(-out.minor, out.currency)} out` : null,
      inn && inn.minor ? `${fmtMoney(inn.minor, inn.currency)} in` : null,
    ].filter(Boolean).join(' · ')
    return (
      <Shell icon={<Receipt className="size-4" />} title={card.title} subtitle={n ? subtitle : 'No transactions match.'}
        hidden={card.rows.length - rows.length} onMore={() => setAll(true)}>
        {n > 0 && (
          <div className="border-t border-border/60 text-[0.7647rem]">
              <Rows items={card.rows} all={all} render={(r) => (
                <div key={r.id} className="flex items-start gap-2 border-b border-border/40 last:border-0">
                  <div className="min-w-0 flex-1 py-1.5 pl-3">
                    <p className="truncate font-medium">{r.merchant ?? 'Unknown'}</p>
                    <p className="truncate text-[0.6471rem] text-muted-foreground">
                      {day(r.date)}{r.category ? ` · ${r.category}` : ''} · {r.account}
                    </p>
                  </div>
                  <div className="shrink-0 whitespace-nowrap py-1.5 pr-3 text-right">
                    <span className={cn('tabular-nums', r.amountMinor > 0 && 'text-(--success)')}>
                      {fmtMoney(r.amountMinor, r.currency, { sign: true })}
                    </span>
                    {r.pending && <p className="text-[0.5882rem] uppercase tracking-wider text-muted-foreground">Pending</p>}
                  </div>
                </div>
              )} />
          </div>
        )}
      </Shell>
    )
  }

  const rows = all ? card.rows : card.rows.slice(0, COLLAPSED)  // for the "Show N more" count
  const max = Math.max(1, ...card.rows.map((r) => r.spentMinor))
  const sum = total(card.rows, (r) => r.spentMinor)
  return (
    <Shell icon={<BarChart3 className="size-4" />} title={card.title}
      subtitle={card.rows.length ? (sum ? `${fmtMoney(sum.minor, sum.currency)} in total` : null) : 'No spending in this period.'}
      hidden={card.rows.length - rows.length} onMore={() => setAll(true)}>
      {card.rows.length > 0 && (
        <div className="flex flex-col gap-2 border-t border-border/60 px-3 py-2.5">
          <Rows items={card.rows} all={all} tailClassName="flex flex-col gap-2 pt-2" render={(r, i) => (
            <div key={`${r.label}-${r.currency}-${i}`}>
              <div className="flex items-baseline justify-between gap-2 text-[0.7059rem]">
                <span className="truncate">{card.groupBy === 'month' && r.label ? month(r.label) : r.label ?? 'Unknown'}</span>
                <span className="shrink-0 tabular-nums text-muted-foreground">{fmtMoney(r.spentMinor, r.currency)}</span>
              </div>
              <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-(--bg-inset)">
                <div className="h-full rounded-full bg-(--accent)" style={{ width: `${Math.max(0, (r.spentMinor / max) * 100)}%` }} />
              </div>
            </div>
          )} />
        </div>
      )}
    </Shell>
  )
}

/** The first COLLAPSED rows, then the rest sliding open when "Show N more" is tapped. */
function Rows<R>({ items, all, render, tailClassName }: {
  items: R[]; all: boolean; render: (r: R, i: number) => React.ReactNode; tailClassName?: string
}) {
  return (<>
    {items.slice(0, COLLAPSED).map((r, i) => render(r, i))}
    {items.length > COLLAPSED && (
      <Collapse open={all}><div className={tailClassName}>{items.slice(COLLAPSED).map((r, i) => render(r, i + COLLAPSED))}</div></Collapse>
    )}
  </>)
}
