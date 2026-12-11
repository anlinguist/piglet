// A piggy bank change drawn from the server's structured card (piggy_banks.card_*, and
// adjustments.card for goals): on a proposal card in a conversation, and on the log note once
// someone accepts it.
import { ArrowRight, Flag, Lock } from 'lucide-react'
import type { AdjustmentRow, ProposalDetails } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { PigSide } from './PiggyBanks'

const monthName = (month: string) => {
  const d = new Date(`${month}-15T12:00:00`)
  return d.toLocaleDateString([], d.getFullYear() === new Date().getFullYear() ? { month: 'long' } : { month: 'long', year: 'numeric' })
}

export function PiggyChange({ details, hideOrderNote = false }: {
  details: ProposalDetails
  /** in the log, where the order no longer needs explaining */
  hideOrderNote?: boolean
}) {
  if (details.kind === 'piggy_move') {
    const amount = fmtMoney(details.amount_minor, details.currency, { whole: details.amount_minor % 100 === 0 })
    return (
      <div className="font-(family-name:--font) tracking-normal">
        <div className="flex items-center justify-center gap-3 py-1">
          <Named name={details.from} />
          <span className="flex flex-col items-center text-(--accent)">
            <span className="text-[0.8824rem] font-semibold tabular-nums text-foreground">{amount}</span>
            <ArrowRight className="size-4" />
          </span>
          <Named name={details.to} />
        </div>
        <p className="mt-1 text-center text-[0.7059rem] text-muted-foreground">For {monthName(details.month)} only</p>
      </div>
    )
  }
  if (details.kind === 'adjustments') return <Adjustments details={details} />
  if (details.kind === 'remove_piggy_bank') {
    return (
      <div className="flex items-center gap-3 font-(family-name:--font) tracking-normal">
        <PigSide fill={0} tone="accent" className="w-11 shrink-0 opacity-60" />
        <div className="min-w-0">
          <p className="text-[0.8824rem] font-semibold">Remove {details.name}</p>
          <p className="text-[0.7059rem] text-muted-foreground">From {monthName(details.month)} on. Earlier months stay as they were.</p>
        </div>
      </div>
    )
  }
  const allNew = details.items.every((i) => i.new)
  const money = (m: number) => fmtMoney(m, details.currency, { whole: m % 100 === 0 })
  return (
    <div className="font-(family-name:--font) tracking-normal">
      <p className="text-[0.8824rem] font-semibold">
        {allNew ? (details.items.length > 1 ? `${details.items.length} new piggy banks` : 'A new piggy bank') : 'Piggy bank changes'}
        <span className="font-normal text-muted-foreground"> from {monthName(details.month)}</span>
      </p>
      <ul className="mt-2 space-y-2">
        {details.items.map((i) => (
          <li key={i.name} className="flex items-center gap-3 rounded-lg bg-(--bg-inset)/50 px-2.5 py-2">
            <PigSide fill={1} tone="accent" className="w-10 shrink-0" />
            <div className="min-w-0 flex-1">
              <p className="truncate text-[0.8235rem] font-semibold">{i.name}</p>
              <p className="truncate text-[0.7059rem] text-muted-foreground">
                {[i.categories.join(', ') || 'No categories yet',
                  i.leftover === 'rollover' ? 'Leftovers roll over'
                    : i.leftover === 'put_toward' ? `Leftovers to ${i.leftover_to}` : 'Resets monthly'].join(' · ')}
              </p>
            </div>
            <p className="shrink-0 text-right tabular-nums">
              {i.was_minor != null && i.was_minor !== i.amount_minor && (
                <span className="block text-[0.6471rem] text-muted-foreground line-through">{money(i.was_minor)}</span>
              )}
              <span className="text-[0.8235rem] font-semibold">{money(i.amount_minor)}</span>
              <span className="text-[0.6471rem] text-muted-foreground">/mo</span>
            </p>
          </li>
        ))}
      </ul>
      {details.in_order && !hideOrderNote && (
        <p className="mt-2 text-[0.7059rem] text-muted-foreground">Shown in this order; the first three fit on the home screen.</p>
      )}
    </div>
  )
}

function Named({ name }: { name: string }) {
  return (
    <span className="flex w-20 flex-col items-center">
      <PigSide fill={1} tone="accent" className="w-12" />
      <span className="mt-0.5 w-full truncate text-center text-[0.7059rem] text-muted-foreground">{name}</span>
    </span>
  )
}

const shortDay = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' })

/** Several goal and piggy bank changes, one row each, then what's free afterwards. */
function Adjustments({ details }: { details: Extract<ProposalDetails, { kind: 'adjustments' }> }) {
  const money = (m: number) => fmtMoney(m, details.currency, { whole: m % 100 === 0 })
  const moves = details.items.some((i) => i.action === 'set_aside' || i.action === 'take_back' || i.action === 'move')
  return (
    <div className="font-(family-name:--font) tracking-normal">
      <p className="text-[0.8824rem] font-semibold">
        {details.items.length === 1 ? 'A change' : `${details.items.length} changes`} to your goals
        {details.items.some((i) => i.action === 'monthly_amount') ? ' and piggy banks' : ''}
        {details.private && <span className="font-normal text-muted-foreground"><Lock className="ml-1.5 inline size-3 align-[-1px]" aria-hidden /> only you</span>}
      </p>
      <ul className="mt-2 space-y-2">
        {details.items.map((i, k) => (
          <li key={k} className="flex items-center gap-3 rounded-lg bg-(--bg-inset)/50 px-2.5 py-2">
            <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-(--accent-subtle) text-(--accent)">
              {i.action === 'monthly_amount' ? <PigSide fill={1} tone="accent" className="w-6" /> : <Flag className="size-3.5" />}
            </span>
            <div className="min-w-0 flex-1">
              <p className="truncate text-[0.8235rem] font-semibold">{rowTitle(i)}</p>
              <p className="truncate text-[0.7059rem] text-muted-foreground">{rowDetail(i)}</p>
            </div>
            <RowAmount row={i} money={money} />
          </li>
        ))}
      </ul>
      {details.pools.map((p) => (
        <p key={p.key} className="mt-2 text-[0.7059rem] text-muted-foreground">
          Free in {p.key === 'shared' ? 'the shared accounts' : 'your own accounts'} after this:{' '}
          <span className="tabular-nums text-foreground">{money(Math.max(0, p.free_after_minor))}</span>
          {p.short_after_minor > 0 && <> · still {money(p.short_after_minor)} short</>}
        </p>
      ))}
      {moves && <p className="mt-1 text-[0.7059rem] text-muted-foreground">Nothing moves between accounts.</p>}
    </div>
  )
}

const rowTitle = (i: AdjustmentRow) => i.action === 'move' ? `${i.name} → ${i.to}` : i.name

function rowDetail(i: AdjustmentRow): string {
  switch (i.action) {
    case 'set_aside': return 'Set aside from free money'
    case 'take_back': return 'Back to free money'
    case 'move': return 'Moved between goals'
    case 'target': return i.target_date ? `New target, by ${shortDay(i.target_date)}` : 'New target, no date'
    case 'monthly_amount': return `Monthly amount from ${monthName(i.month)}`
  }
}

function RowAmount({ row: i, money }: { row: AdjustmentRow; money: (m: number) => string }) {
  const was = (i.action === 'target' || i.action === 'monthly_amount') && i.was_minor !== i.amount_minor ? i.was_minor : null
  return (
    <p className="shrink-0 text-right tabular-nums">
      {was != null && <span className="block text-[0.6471rem] text-muted-foreground line-through">{money(was)}</span>}
      <span className={`text-[0.8235rem] font-semibold ${i.action === 'take_back' ? 'text-muted-foreground' : ''}`}>
        {i.action === 'set_aside' ? '+' : i.action === 'take_back' ? '−' : ''}{money(i.amount_minor)}
      </span>
      {i.action === 'monthly_amount' && <span className="text-[0.6471rem] text-muted-foreground">/mo</span>}
    </p>
  )
}
