// One purchase from a piggy bank sheet: count it or leave it out, move it to any other piggy
// bank (that choice wins over its category), or split it across several (splits.py). Applies right away: the person tapping is the one
// deciding, so there's no proposal. Changing a category is something to ask Piglet.
import { useEffect, useState } from 'react'
import { ChevronLeft } from 'lucide-react'
import { SplitEditor } from './SplitEditor'
import { getCategories, updateTransaction, type Category, type PiggyBankDetail, type PiggyBankRow } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { Switch } from '@/components/settings/Grouped'
import { FindInGmail } from './FindInGmail'
import { PigChoice } from './SortButtons'

type Purchase = PiggyBankDetail['purchases'][number]

export function PurchaseEditor({ purchase, pigId, pigs, currency, onBack, onChanged }: {
  purchase: Purchase; currency: string; onBack: () => void
  /** the piggy bank it's in now */
  pigId: string
  /** every piggy bank this month, in order */
  pigs: PiggyBankRow[]
  /** after a change: a short note for the list ("Moved to Groceries") */
  onChanged: (note: string | null) => void
}) {
  const [cats, setCats] = useState<Category[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [splitting, setSplitting] = useState(false)
  useEffect(() => { void getCategories().then((r) => setCats(r.categories), () => {}) }, [])  // for "put it back"

  const run = async (body: Parameters<typeof updateTransaction>[1], note: string | null) => {
    setBusy(true); setError(null)
    try { await updateTransaction(purchase.id, body); onChanged(note) } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const excluded = !!purchase.budget_excluded
  // What its category feeds, for "put it back" once it's been moved by hand.
  const fromCategory = cats?.find((c) => c.id === purchase.category_id)?.piggy_banks ?? []
  const day = new Date(`${purchase.date}T12:00:00`).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })
  return (
    <div>
      <button onClick={onBack} className="-ml-1 mb-2 flex items-center gap-0.5 text-[0.8235rem] text-(--accent)">
        <ChevronLeft className="size-4" /> Purchases
      </button>
      <div className="text-center">
        <p className="text-[1.6rem] font-semibold leading-tight tabular-nums">{fmtMoney(-(purchase.total_minor ?? purchase.amount_minor), currency)}</p>
        <p className="mt-0.5 text-[0.8824rem]">{purchase.merchant}</p>
        <p className="text-[0.7059rem] text-muted-foreground">
          {day} · {purchase.account}{purchase.mask ? ` ••${purchase.mask}` : ''}{purchase.pending ? ' · Pending' : ''}
        </p>
        <div className="mt-1"><FindInGmail merchant={purchase.merchant} amountMinor={purchase.amount_minor} date={purchase.date} /></div>
      </div>

      <div className="settings-group mt-4 overflow-hidden rounded-xl border border-border bg-(--bg-surface)">
        <div className="flex items-center gap-3 px-4 py-3">
          <span className="min-w-0 flex-1">
            <span className="block text-[0.8824rem]">Count in piggy banks</span>
            <span className="block text-[0.7059rem] text-muted-foreground">Turn off for things like a work expense that gets reimbursed.</span>
          </span>
          <Switch label="Count in piggy banks" checked={!excluded} disabled={busy}
            onChange={(v) => void run({ budget_excluded: !v }, v ? 'Counted again' : 'Left out of piggy banks')} />
        </div>
      </div>

      {splitting || purchase.split ? (
        <SplitEditor purchase={purchase} pigs={pigs} pigId={pigId} currency={currency} busy={busy} editing={splitting}
          onEdit={() => setSplitting(true)}
          onSave={(parts) => void run({ splits: parts }, parts.length ? `Split ${parts.length} ways` : 'Not split anymore')} />
      ) : pigs.length > 1 && (
        <div>
          <p className="mb-1.5 mt-5 px-1 font-mono text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground">Piggy bank</p>
          <PigChoice options={pigs.map((p) => ({ id: p.id, name: p.name }))} pigs={Object.fromEntries(pigs.map((p) => [p.id, p]))}
            currency={currency} selected={pigId} busy={busy ? '' : null}
            onPick={(p) => void run({ piggy_bank_id: p.id }, `Moved to ${p.name}`)} />
          {!!purchase.sorted && fromCategory.length === 1 && fromCategory[0]!.id !== pigId && (
            <button disabled={busy} onClick={() => void run({ piggy_bank_id: '' }, `Back to ${fromCategory[0]!.name}`)}
              className="mt-1.5 px-1 text-[0.7059rem] text-(--accent)">
              Put it back in {fromCategory[0]!.name}, where {purchase.category} goes
            </button>
          )}
          {purchase.amount_minor < 0 && (
            <button disabled={busy} onClick={() => setSplitting(true)} className="mt-3 block px-1 text-[0.7647rem] text-(--accent)">
              Split it between piggy banks
            </button>
          )}
        </div>
      )}

      {error && <p className="mt-2 text-xs text-(--danger)">{error}</p>}
    </div>
  )
}
