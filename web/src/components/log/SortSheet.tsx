// Purchases waiting to be sorted: each is in a category several piggy banks share, so it counts
// toward none until someone says which one it came from. Opened from "N to sort" on the log.
import { useEffect, useState } from 'react'
import { X } from 'lucide-react'
import { useSheetDrag } from '@/hooks/useSheetDrag'
import { getToSort, type PiggyBankRow, type ToSort } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { FindInGmail } from './FindInGmail'
import { SortButtons } from './SortButtons'
import { SheetBody } from '@/components/ui/sheet-body'

export function SortSheet({ month, pigs, onChanged, onClose, onDismissed, closing }: {
  month: string
  pigs: Record<string, PiggyBankRow>
  /** a purchase was sorted: the log's piggy banks should refresh */
  onChanged: () => void
  onClose: () => void; onDismissed: () => void; closing: boolean
}) {
  const [items, setItems] = useState<ToSort[] | null | 'error'>(null)
  const [sorted, setSorted] = useState<Set<string>>(new Set())
  const drag = useSheetDrag(onDismissed)
  useEffect(() => { void getToSort(month).then((r) => setItems(r.purchases), () => setItems('error')) }, [month])
  const left = items && items !== 'error' ? items.filter((p) => !sorted.has(p.id)).length : 0
  return (
    <div className={`modal-overlay ${closing ? 'modal-overlay--exit' : ''}`} onClick={onClose}>
      <div className={`modal ${closing ? 'modal--exit' : ''}`} onClick={(e) => e.stopPropagation()} {...drag}>
        <div className="sheet-handle" />
        <div className="modal-header">
          <h2 className="modal-title">Which piggy bank?</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}><X className="size-4" /></button>
        </div>
        <SheetBody bodyClassName="settings" className="p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
          <p className="mb-3 px-1 text-[0.7647rem] text-muted-foreground">
            These are in categories more than one piggy bank shares, so they don’t count anywhere until you pick.
          </p>
          {items === null && <p className="px-1 text-[0.7647rem] text-muted-foreground">Loading…</p>}
          {items === 'error' && <p className="px-1 text-xs text-(--danger)">Couldn’t load purchases to sort.</p>}
          {items && items !== 'error' && (
            <ul className="space-y-2">
              {items.map((p) => (
                <li key={p.id}>
                  <ToSortCard p={p} pigs={pigs} onSorted={() => { setSorted((s) => new Set(s).add(p.id)); onChanged() }} />
                </li>
              ))}
            </ul>
          )}
          {items && items !== 'error' && left === 0 && (
            <p className="mt-3 px-1 text-center text-[0.7647rem] text-muted-foreground">All sorted.</p>
          )}
        </SheetBody>
      </div>
    </div>
  )
}

/** One purchase waiting to be sorted, with a button per piggy bank it could go to (also in the
 *  "things need you" sheet). */
export function ToSortCard({ p, pigs, onSorted }: { p: ToSort; pigs: Record<string, PiggyBankRow>; onSorted: () => void }) {
  const day = new Date(`${p.date}T12:00:00`).toLocaleDateString([], { month: 'short', day: 'numeric' })
  return (
    <div className="rounded-xl border border-border bg-(--bg-surface) px-4 py-3">
      <div className="mb-2 flex items-baseline justify-between gap-3">
        <span className="min-w-0">
          <span className="block truncate text-[0.8824rem]">{p.merchant}</span>
          <span className="block text-[0.7059rem] text-muted-foreground">
            {day}{p.category ? ` · ${p.category}` : ''} · {p.account}{p.mask ? ` ••${p.mask}` : ''}{p.pending ? ' · Pending' : ''}
          </span>
        </span>
        <span className="shrink-0 text-[0.8824rem] font-semibold tabular-nums">{p.amount_minor > 0 ? `${fmtMoney(p.amount_minor, p.currency)} refund` : fmtMoney(-p.amount_minor, p.currency)}</span>
      </div>
      <div className="-mt-1 mb-2"><FindInGmail merchant={p.merchant} amountMinor={p.amount_minor} date={p.date} /></div>
      <SortButtons txnId={p.id} options={p.options} suggested={p.suggested} pigs={pigs} currency={p.currency} onSorted={onSorted} />
    </div>
  )
}
