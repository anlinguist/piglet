// One piggy bank in detail: the animated pig, how this month adds up, what feeds it, and the
// purchases that came out of it. Opened by tapping a pig on the log. When you view it by week or
// pay period, one line above the month's numbers says how that stretch is going. At the bottom,
import { useEffect, useState } from 'react'
import { ChevronRight, MessageSquareText, X } from 'lucide-react'
import { useSheetDrag } from '@/hooks/useSheetDrag'
import { getPiggyBank, type PiggyBankDetail, type PiggyBankRow, type PiggyView } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { fillOf, heatText, PigSide, toneOf } from './PiggyBanks'
import { PurchaseEditor } from './PurchaseEditor'

export function PiggyBankSheet({ pig, pigs, month, view = 'month', currency, onAsk, onChanged, onClose, onDismissed, closing }: {
  pig: PiggyBankRow; month: string; currency: string; onAsk: () => void
  /** how home is viewing the piggy banks (the sheet's lens line follows it) */
  view?: PiggyView
  /** all of this month's piggy banks, in order: a purchase can be moved to any of them */
  pigs: PiggyBankRow[]
  /** a purchase was sorted: the log's piggy banks should refresh */
  onChanged: () => void
  /** move it one place earlier (-1) or later (+1) on your own home */
  onClose: () => void; onDismissed: () => void; closing: boolean
}) {
  const [detail, setDetail] = useState<PiggyBankDetail | null | 'error'>(null)
  const [editing, setEditing] = useState<PiggyBankDetail['purchases'][number] | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const drag = useSheetDrag(onDismissed)
  const reload = () => getPiggyBank(pig.id, month, view).then(setDetail, () => setDetail('error'))
  useEffect(() => { void reload() }, [pig.id, month, view]) // eslint-disable-line react-hooks/exhaustive-deps
  const p = detail && detail !== 'error' ? detail.piggy_bank : pig
  const tone = toneOf(p)
  const over = p.left_minor < 0
  const money = (m: number, sign = false) => fmtMoney(m, currency, { sign })
  const monthName = new Date(`${month}-15T12:00:00`).toLocaleDateString([], { month: 'long' })
  const leftover = p.leftover === 'rollover' ? 'Whatever’s left rolls into next month.'
    : p.leftover === 'put_toward' && p.leftover_to ? `Whatever’s left goes toward ${p.leftover_to}.`
    : 'It starts fresh each month.'
  // The sheet is always full height, so it never jumps as purchases load or from one piggy bank to
  // the next: the pig and what's left stay put at the top, and everything under them scrolls as one.
  const lines: [string, string][] = [
    [`${monthName}’s amount`, money(p.monthly_minor)],
    ['Rolled over and moved', money((p.carried_minor ?? 0) + (p.moved_minor ?? 0), true)],
    ['Spent', money(-p.spent_minor)],
  ]
  const purchases = detail && detail !== 'error' ? detail.purchases : null
  return (
    <div className={`modal-overlay ${closing ? 'modal-overlay--exit' : ''}`} onClick={onClose}>
      <div className={`modal ${closing ? 'modal--exit' : ''}`} onClick={(e) => e.stopPropagation()} {...drag}
        style={{ height: 'min(85vh, calc(var(--vv-h, 100dvh) - 16px))' }}>
        <div className="sheet-handle" />
        <div className="modal-header">
          <h2 className="modal-title">{p.name}</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}><X className="size-4" /></button>
        </div>
        {editing ? (
          <div className="modal-body settings p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
            <PurchaseEditor purchase={editing} pigId={pig.id} pigs={pigs.filter((x) => !x.goal)} currency={currency} onBack={() => setEditing(null)}
              onChanged={(n) => { setNote(n); setEditing(null); void reload(); onChanged() }} />
          </div>
        ) : (<>
          <div className="settings flex shrink-0 flex-col items-center px-4 pb-3 pt-5 text-center">
            <PigSide fill={fillOf(p)} tone={tone} heat animated className="w-44" />
            <p className="mt-2 text-[1.6rem] font-semibold leading-tight tabular-nums text-foreground" style={{ color: heatText(fillOf(p), over) }}>
              {over ? `${fmtMoney(-p.left_minor, currency)} over` : `${fmtMoney(p.left_minor, currency)} left`}
            </p>
            <p className="text-[0.7647rem] text-muted-foreground">of {money(p.available_minor)} in {monthName}</p>
          </div>
          <div className="modal-body settings border-t border-border px-4 pb-4">

          <p className={cn('mt-4 rounded-xl border border-border bg-(--bg-surface) px-4 py-2.5 text-[0.8235rem]',
            (p.view ? p.view.left_minor : p.left_minor) < 0 && 'text-(--danger)')}>
            {p.view
              ? <>{p.view.lens === 'week' ? 'This week' : 'This pay period'}: {fmtMoney(Math.max(0, p.view.spent_minor), currency, { whole: true })} of {fmtMoney(p.view.share_minor, currency, { whole: true })} spent</>
              : <>This month: {fmtMoney(Math.max(0, p.spent_minor), currency, { whole: true })} of {fmtMoney(p.available_minor, currency, { whole: true })} spent</>}
          </p>
          <ul className="settings-group mt-2 overflow-hidden rounded-xl border border-border bg-(--bg-surface) text-[0.8235rem]">
            {lines.map(([k, v]) => (
              <li key={k} className="flex justify-between px-4 py-2.5"><span className="text-muted-foreground">{k}</span><span className="tabular-nums">{v}</span></li>
            ))}
          </ul>
          {/* What feeds it and its leftover rule, or (after editing a purchase) what changed. */}
          <p className={cn('mt-2 px-1 text-[0.7059rem] leading-[1.3]', note ? 'text-(--accent)' : 'text-muted-foreground')}>
            {note ?? <>{p.categories.length ? `Fed by ${p.categories.map((c) => c.shared ? `${c.name} (shared, sorted by hand)` : c.name).join(', ')}. ` : 'No categories feed it yet. '}{leftover}</>}
          </p>

          {/* Every purchase, in the sheet's own scroll; none, loading or an error is one row-sized card. */}
          <p className="mb-1.5 mt-4 px-1 font-mono text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground">
            Purchases{purchases && purchases.length > 1 ? ` · ${purchases.length}` : ''}
          </p>
          <ul className="settings-group overflow-hidden rounded-xl border border-border bg-(--bg-surface) text-[0.8235rem] [&>li+li]:border-t [&>li+li]:border-border [&>li]:min-h-[3.75rem]"
            aria-label={purchases ? `${purchases.length} ${purchases.length === 1 ? 'purchase' : 'purchases'}` : undefined}>
            {detail === null ? <li className="flex items-center px-4 text-muted-foreground">Loading…</li>
              : detail === 'error' ? <li className="flex items-center px-4 text-muted-foreground">Couldn’t load purchases.</li>
              : detail.purchases.length === 0 ? <li className="flex items-center px-4 text-muted-foreground">No purchases yet this month.</li>
              : detail.purchases.map((t) => (
                <li key={t.id}>
                  <button onClick={() => { setNote(null); setEditing(t) }}
                    className="flex min-h-[3.75rem] w-full items-center justify-between gap-3 px-4 py-2 text-left transition-colors active:bg-(--bg-inset)">
                    <span className={cn('min-w-0', t.budget_excluded && 'opacity-55')}>
                      <span className="block truncate">{t.merchant}</span>
                      <span className="block truncate text-[0.7059rem] text-muted-foreground">
                        {new Date(`${t.date}T12:00:00`).toLocaleDateString([], { month: 'short', day: 'numeric' })}
                        {t.category && p.categories.length > 1 ? ` · ${t.category}` : ''}
                        {t.pending ? ' · Pending' : ''}{t.budget_excluded ? ' · Left out' : ''}{t.split ? ' · Split' : ''}
                        {t.budget_date ? ` · Paid early, counts in ${new Date(`${t.budget_date}T12:00:00`).toLocaleDateString([], { month: 'long' })}` : ''}
                      </span>
                    </span>
                    <span className="flex shrink-0 items-center gap-1">
                      <span className={cn('tabular-nums', t.budget_excluded && 'line-through opacity-55')}>{money(-t.amount_minor)}</span>
                      <ChevronRight className="size-3.5 text-muted-foreground" />
                    </span>
                  </button>
                </li>
              ))}
          </ul>

          </div>
          {/* Always in reach at the very bottom, below the scrolling part. */}
          <div className="settings shrink-0 border-t border-border px-4 pb-[max(12px,env(safe-area-inset-bottom))] pt-3">
            <Button variant="approve" className="h-10 w-full gap-2" onClick={onAsk}>
              <MessageSquareText className="size-4" /> Ask Piglet about {p.name}
            </Button>
          </div>
        </>)}
      </div>
    </div>
  )
}


export function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <>
      <p className="mb-1.5 mt-5 px-1 font-mono text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground">{title}</p>
      <ul className="settings-group overflow-hidden rounded-xl border border-border bg-(--bg-surface) text-[0.8235rem]">{children}</ul>
    </>
  )
}
