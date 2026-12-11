// "Which piggy bank?" for one purchase in a category several piggy banks share: a pig per piggy
// bank. It starts with the ones its category feeds and the first three on the home screen (in
// home order, last time's highlighted), and "More" opens the rest: any piggy bank can take it.
// Applies right away; the server marks the space's question answered and everyone's piggy
// banks refresh.
import { useState } from 'react'
import { Check, ChevronDown } from 'lucide-react'
import { updateTransaction, type PiggyBankRow, type SortOption } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { cn } from '@/lib/utils'
import { fillOf, PigSide, toneOf } from './PiggyBanks'
import { Collapse } from '@/components/ui/collapse'

export type SortAnswer = { piggy_bank_id: string; name: string; by?: string }

export function SortButtons({ txnId, options, suggested, answer, pigs, currency = 'USD', onSorted }: {
  txnId: string; options: SortOption[]; suggested?: string | null
  answer?: SortAnswer | null
  /** this month's piggy banks, to draw each option as its pig with what's left */
  pigs?: Record<string, PiggyBankRow>
  currency?: string
  onSorted?: (a: SortAnswer) => void
}) {
  const [done, setDone] = useState<SortAnswer | null>(answer ?? null)
  const [more, setMore] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const shown = answer ?? done
  if (shown) {
    return (
      <p className="flex items-center gap-1.5 text-[0.7647rem] text-muted-foreground">
        <Check className="size-3.5 text-(--accent)" />
        In <span className="font-medium text-foreground">{shown.name}</span>{shown.by ? ` · sorted by ${shown.by}` : ''}
      </p>
    )
  }
  const pick = async (o: SortOption) => {
    setBusy(o.id); setError(null)
    try {
      await updateTransaction(txnId, { piggy_bank_id: o.id })
      const a = { piggy_bank_id: o.id, name: o.name }
      setDone(a); onSorted?.(a)
    } catch (e) { setError((e as Error).message) } finally { setBusy(null) }
  }
  // Every spending piggy bank in home order (goals don't count purchases: a savings goal or a card
  // payoff is never where one goes); the category's ones and the home screen's first three up front.
  const all: SortOption[] = pigs ? Object.values(pigs).filter((p) => !p.goal).map((p) => ({ id: p.id, name: p.name })) : options
  const front = new Set([...all.slice(0, 3), ...options].map((o) => o.id))
  const first = [...all.filter((o) => front.has(o.id)), ...options.filter((o) => !all.some((a) => a.id === o.id))]
  const rest = all.filter((o) => !front.has(o.id))
  // Two to a row: an odd one out up front takes the next one with it, so no gap is left.
  if (first.length % 2 && rest.length) first.push(rest.shift()!)
  return (
    <div>
      <PigChoice options={first} pigs={pigs} currency={currency} highlighted={suggested} busy={busy}
        note={(o) => (o.id === suggested ? 'Last time' : null)} onPick={(o) => void pick(o)} />
      {rest.length > 0 && (
        <Collapse open={more}>
          <div className="pt-2">
            <PigChoice options={rest} pigs={pigs} currency={currency} busy={busy} onPick={(o) => void pick(o)} />
          </div>
        </Collapse>
      )}
      {rest.length > 0 && (
        <button onClick={() => setMore((m) => !m)}
          className="mt-1.5 flex w-full items-center justify-center gap-1 py-1 text-[0.7059rem] text-(--accent)">
          {more ? 'Fewer' : `${rest.length} more piggy bank${rest.length === 1 ? '' : 's'}`}
          <ChevronDown className={cn('size-3.5 transition-transform duration-250', more && 'rotate-180')} />
        </button>
      )}
      {error && <p className="mt-1 text-xs text-(--danger)">{error}</p>}
    </div>
  )
}

/** Piggy banks as little pigs to pick from: each filled to what it has left, with its name and
 *  the amount under it. ``selected`` gets a check; ``highlighted`` an accent border. */
export function PigChoice({ options, pigs, currency = 'USD', selected, highlighted, busy, note, onPick }: {
  options: SortOption[]; pigs?: Record<string, PiggyBankRow>; currency?: string
  selected?: string | null; highlighted?: string | null; busy?: string | null
  /** replaces the amount line (e.g. "Last time") */
  note?: (o: SortOption) => string | null
  onPick: (o: SortOption) => void
}) {
  return (
    <div className="grid grid-cols-[repeat(auto-fill,minmax(6.25rem,1fr))] gap-2">
      {options.map((o) => {
        const pig = pigs?.[o.id]
        const left = pig?.left_minor
        const current = o.id === selected
        return (
          <button key={o.id} disabled={busy != null || current} onClick={() => onPick(o)} aria-pressed={current}
            className={cn('relative flex flex-col items-center rounded-xl border px-1.5 pb-2 pt-2 text-center transition-transform active:scale-[0.96]',
              current || o.id === highlighted ? 'border-(--accent) bg-(--accent-subtle)' : 'border-border bg-background',
              busy === o.id && 'opacity-60')}>
            {current && <Check className="absolute right-1.5 top-1.5 size-3.5 text-(--accent)" />}
            <PigSide fill={pig ? fillOf(pig) : 1} tone={pig ? toneOf(pig) : 'accent'} heat={!!pig} className="w-14" />
            <span className="mt-1 line-clamp-2 text-[0.7059rem] leading-tight text-foreground">{o.name}</span>
            <span className="text-[0.6471rem] tabular-nums text-muted-foreground">
              {note?.(o) ?? (left == null ? '' : left < 0
                ? `${fmtMoney(-left, currency, { whole: true })} over` : `${fmtMoney(left, currency, { whole: true })} left`)}
            </span>
          </button>
        )
      })}
    </div>
  )
}
