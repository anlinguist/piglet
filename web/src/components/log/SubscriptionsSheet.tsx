// Subscriptions and bills Piglet found, in your view, without asking in chat. Tap one to say
// you cancelled it (it leaves the list, and a charge afterwards is flagged), that it isn't one
// (it never comes back), or that work pays it back (its charges stay out of piggy banks and the
// monthly total).
import { useEffect, useState } from 'react'
import { Briefcase, ChevronDown, CircleSlash, EyeOff, X } from 'lucide-react'
import { useSheetDrag } from '@/hooks/useSheetDrag'
import { getRecurring, setRecurringChoice, type RecurringChoice, type RecurringRow } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { cn } from '@/lib/utils'
import { Collapse } from '@/components/ui/collapse'
import { SheetBody } from '@/components/ui/sheet-body'

const CADENCE = { weekly: 'Weekly', biweekly: 'Every 2 weeks', monthly: 'Monthly', yearly: 'Yearly' } as const
export type Recurring = { currency: string; subscriptions: RecurringRow[]; bills: RecurringRow[] }

/** What these cost a month: active ones in the space's currency, not ones work pays back. */
export const monthlyTotal = (rows: RecurringRow[], currency: string) =>
  rows.filter((r) => !r.stale && !r.paid_back && r.currency === currency).reduce((s, r) => s + r.monthly_minor, 0)

// Next (the server's order: the soonest charge first) or by cost: what each costs a month, so a
// yearly charge ranks by its monthly share. The choice is remembered on this device.
type Order = 'next' | 'cost'
const ORDER_KEY = 'piglet:recurring-order'
const byCost = (rows: RecurringRow[]) =>
  [...rows].sort((a, b) => b.monthly_minor - a.monthly_minor || a.merchant.localeCompare(b.merchant))

export function SubscriptionsSheet({ initial, onLoaded, onToast, onClose, onDismissed, closing }: {
  /** what Home already fetched, so the sheet opens full instead of growing when it loads */
  initial: Recurring | null
  onLoaded: (data: Recurring) => void
  onToast: (text: string) => void
  onClose: () => void; onDismissed: () => void; closing: boolean
}) {
  const [data, setData] = useState<Recurring | null | 'error'>(initial)
  const [tab, setTab] = useState<'subscriptions' | 'bills'>('subscriptions')
  const [open, setOpen] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [showStale, setShowStale] = useState(false)
  const [order, setOrder] = useState<Order>(() => {
    try { return localStorage.getItem(ORDER_KEY) === 'cost' ? 'cost' : 'next' } catch { return 'next' }
  })
  const chooseOrder = (o: Order) => { setOrder(o); try { localStorage.setItem(ORDER_KEY, o) } catch { /* this visit only */ } }
  const sorted = (rows: RecurringRow[]) => (order === 'cost' ? byCost(rows) : rows)
  const drag = useSheetDrag(onDismissed)
  // Refreshed quietly on open and after each choice; a failed refresh keeps what's shown.
  const load = () => getRecurring().then((d) => { setData(d); onLoaded(d) }, () => setData((cur) => cur ?? 'error'))
  useEffect(() => { void load() }, [])

  const choose = async (r: RecurringRow, choice: RecurringChoice, note: string) => {
    setBusy(true)
    try { await setRecurringChoice(r.id, choice); onToast(note); setOpen(null); await load() } catch (e) { onToast((e as Error).message) } finally { setBusy(false) }
  }
  const rows = data && data !== 'error' ? data[tab] : []
  const cur = data && data !== 'error' ? data.currency : 'USD'
  const counted = rows.filter((r) => !r.stale && !r.paid_back && r.currency === cur)
  const monthly = monthlyTotal(rows, cur)
  const active = rows.filter((r) => !r.stale)
  const stale = rows.filter((r) => r.stale)
  const paidBack = rows.filter((r) => r.paid_back && !r.stale)
  return (
    <div className={`modal-overlay ${closing ? 'modal-overlay--exit' : ''}`} onClick={onClose}>
      <div className={`modal ${closing ? 'modal--exit' : ''}`} onClick={(e) => e.stopPropagation()} {...drag}>
        <div className="sheet-handle" />
        <div className="modal-header">
          <h2 className="modal-title">Subscriptions &amp; bills</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}><X className="size-4" /></button>
        </div>
        <SheetBody bodyClassName="settings" className="p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
          <div className="mb-3 grid grid-cols-2 rounded-lg bg-(--bg-inset) p-0.5 text-[0.7647rem]">
            {(['subscriptions', 'bills'] as const).map((t) => (
              <button key={t} onClick={() => { setTab(t); setOpen(null) }}
                className={cn('rounded-md py-1.5 font-medium', tab === t ? 'bg-(--bg-surface) text-foreground shadow-sm' : 'text-muted-foreground')}>
                {t === 'subscriptions' ? 'Subscriptions' : 'Bills'}
              </button>
            ))}
          </div>
          {data === null && <p className="flex min-h-[40dvh] items-center justify-center text-[0.7647rem] text-muted-foreground">Loading…</p>}
          {data === 'error' && <p className="px-1 text-xs text-(--danger)">Couldn’t load them.</p>}
          {data && data !== 'error' && (<>
            <div className="mb-4 text-center">
              <p className="text-[2rem] font-semibold leading-tight tabular-nums">{fmtMoney(monthly, cur, { whole: true })}<span className="text-base font-normal text-muted-foreground"> / month</span></p>
              <p className="text-[0.7647rem] text-muted-foreground">
                {counted.length ? `${counted.length} ${tab === 'bills' ? 'bill' : 'subscription'}${counted.length === 1 ? '' : 's'}` : `No ${tab} found yet`}
                {paidBack.length > 0 && ` · ${paidBack.length} paid back by work`}
              </p>
            </div>
            {active.length > 1 && (
              <div className="mb-2 flex items-center justify-between px-1">
                <span className="font-mono text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground">
                  {order === 'cost' ? 'Most per month first' : 'Soonest first'}
                </span>
                <div role="radiogroup" aria-label="Sort by" className="flex rounded-full border border-border bg-(--bg-surface)/60 p-0.5 text-[0.6471rem]">
                  {(['next', 'cost'] as const).map((o) => (
                    <button key={o} type="button" role="radio" aria-checked={order === o} onClick={() => chooseOrder(o)}
                      className={cn('rounded-full px-2.5 py-0.5 transition-colors duration-300',
                        order === o ? 'bg-(--accent-subtle) font-semibold text-(--accent)' : 'text-muted-foreground')}>
                      {o === 'next' ? 'Next' : 'Cost'}
                    </button>
                  ))}
                </div>
              </div>
            )}
            <RowList rows={sorted(active)} open={open} setOpen={setOpen} busy={busy} tab={tab} choose={choose} />
            {stale.length > 0 && (<>
              <button onClick={() => setShowStale((v) => !v)}
                className="mb-1.5 mt-5 flex w-full items-center gap-1 px-1 font-mono text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground">
                No recent charge ({stale.length}) <ChevronDown className={cn('size-3 transition-transform duration-250', showStale && 'rotate-180')} />
              </button>
              <Collapse open={showStale}><RowList rows={sorted(stale)} open={open} setOpen={setOpen} busy={busy} tab={tab} choose={choose} /></Collapse>
            </>)}
          </>)}
        </SheetBody>
      </div>
    </div>
  )
}

const day = (d: string | null) => d ? new Date(`${d}T12:00:00`).toLocaleDateString([], { month: 'short', day: 'numeric' }) : ''
/** "Sapphire ••1234" -> "••1234": the card's last digits are what people recognize. */
const card = (account: string) => /••\S+$/.exec(account)?.[0] ?? account

export function RowList({ rows, open, setOpen, busy, tab, choose }: {
  rows: RecurringRow[]; open: string | null; setOpen: (id: string | null) => void; busy: boolean
  tab: 'subscriptions' | 'bills'; choose: (r: RecurringRow, c: RecurringChoice, note: string) => Promise<void>
}) {
  return (
    <ul className="settings-group overflow-hidden rounded-xl border border-border bg-(--bg-surface)">
      {rows.map((r) => (
        <li key={r.id} className="border-b border-border/40 last:border-0">
          <button className="flex w-full items-center gap-3 px-3.5 py-2.5 text-left" onClick={() => setOpen(open === r.id ? null : r.id)}>
            <span className={cn('flex size-8 shrink-0 items-center justify-center rounded-full text-[0.8235rem] font-semibold',
              r.paid_back ? 'bg-(--bg-inset) text-muted-foreground' : 'bg-(--accent-subtle) text-(--accent)')}>
              {r.merchant.trim().charAt(0).toUpperCase()}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[0.8824rem]">{r.merchant}</span>
              <span className="block truncate text-[0.6471rem] text-muted-foreground">
                {r.paid_back ? 'Paid back by work · ' : ''}{r.stale ? `Last ${day(r.last)}` : `${CADENCE[r.cadence]}${r.next ? ` · next ${day(r.next)}` : ''}`} · {card(r.account)}
              </span>
            </span>
            <span className={cn('shrink-0 text-[0.8824rem] tabular-nums', r.paid_back && 'text-muted-foreground line-through decoration-1')}>
              {r.variable ? '~' : ''}{fmtMoney(r.amount_minor, r.currency)}
            </span>
          </button>
          <Collapse open={open === r.id}>
            <div className="mx-3.5 mb-3 overflow-hidden rounded-lg border border-border/60 bg-background">
              <Action icon={<CircleSlash className="size-4" />} disabled={busy} title="I cancelled this"
                note="Hide it, and tell me if it charges again"
                onClick={() => void choose(r, 'cancelled', `${r.merchant}: cancelled. Piglet will flag it if it charges again.`)} />
              {r.paid_back
                ? <Action icon={<Briefcase className="size-4" />} disabled={busy} title="Not paid back anymore"
                    note="Count it in piggy banks again"
                    onClick={() => void choose(r, 'not_paid_back', `${r.merchant} counts in piggy banks again.`)} />
                : <Action icon={<Briefcase className="size-4" />} disabled={busy} title="Paid back by work"
                    note="Keep it out of piggy banks and the monthly total"
                    onClick={() => void choose(r, 'paid_back', `${r.merchant}: paid back by work, left out of piggy banks.`)} />}
              <Action icon={<EyeOff className="size-4" />} disabled={busy} title={`Not a ${tab === 'bills' ? 'bill' : 'subscription'}`}
                note="Never show it here again"
                onClick={() => void choose(r, 'not_recurring', `${r.merchant} won’t show here again.`)} />
            </div>
          </Collapse>
        </li>
      ))}
    </ul>
  )
}

function Action({ icon, title, note, ...props }: { icon: React.ReactNode; title: string; note: string }
  & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button {...props} className="flex w-full items-center gap-3 border-b border-border/50 px-3 py-2.5 text-left last:border-0 active:bg-(--bg-inset) disabled:opacity-50">
      <span className="shrink-0 text-(--accent)">{icon}</span>
      <span className="min-w-0">
        <span className="block text-[0.8235rem] text-foreground">{title}</span>
        <span className="block text-[0.6471rem] text-muted-foreground">{note}</span>
      </span>
    </button>
  )
}
