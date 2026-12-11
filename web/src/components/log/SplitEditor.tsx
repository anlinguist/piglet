// Splitting a purchase across piggy banks (splits.py), by hand: the purchase is one bar cut into
// colored parts, and dragging a handle between two parts moves money between just those two, so the
// parts always add up. Each part's amount can also be typed (the largest other part makes up the
// difference). Add a piggy bank (it takes half of the largest part) or remove one (its money goes to
// the largest left). Once saved, the parts show as a list with "Change" and "Undo".
import { useRef, useState } from 'react'
import { Plus, X } from 'lucide-react'
import type { PiggyBankDetail, PiggyBankRow, SplitPart } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'

type Purchase = PiggyBankDetail['purchases'][number]
type Part = { pig: string; minor: number }

// Rose, brass, then paler and fainter versions of each: distinct in both themes (dark mode's brand is its accent).
const COLORS = ['var(--accent)', 'var(--gold)', 'color-mix(in oklab, var(--accent) 45%, var(--bg-surface))',
  'color-mix(in oklab, var(--gold) 45%, var(--bg-surface))', 'var(--text-muted)', 'color-mix(in oklab, var(--accent) 20%, var(--bg-surface))']
const MAX_PARTS = 6

export function SplitEditor({ purchase, pigs, pigId, currency, busy, editing, onEdit, onSave }: {
  purchase: Purchase; pigs: PiggyBankRow[]; pigId: string; currency: string; busy: boolean; editing: boolean
  onEdit: () => void; onSave: (parts: SplitPart[]) => void
}) {
  const total = -(purchase.total_minor ?? purchase.amount_minor)
  // Whole dollars while dragging a purchase of $20 or more; cents for small ones.
  const step = total >= 2_000 ? 100 : 1
  const min = Math.min(step, Math.floor(total / MAX_PARTS)) || 1
  const [parts, setParts] = useState<Part[]>(() => {
    if (purchase.parts?.length) return purchase.parts.map((p) => ({ pig: p.piggy_bank_id, minor: p.amount_minor }))
    const other = pigs.find((p) => p.id !== pigId)?.id
    const half = Math.round(total / 2 / step) * step || Math.floor(total / 2)
    return other ? [{ pig: pigId, minor: total - half }, { pig: other, minor: half }] : [{ pig: pigId, minor: total }]
  })
  const [typing, setTyping] = useState<{ i: number; text: string } | null>(null)
  const [adding, setAdding] = useState(false)
  const bar = useRef<HTMLDivElement>(null)
  const name = (id: string) => pigs.find((p) => p.id === id)?.name ?? 'Piggy bank'
  const money = (m: number) => fmtMoney(m, currency)
  const label = 'mb-1.5 mt-5 px-1 font-mono text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground'

  if (!editing && purchase.parts) {
    return (
      <div>
        <p className={label}>Split between</p>
        <Bar parts={purchase.parts.map((p) => ({ pig: p.piggy_bank_id, minor: p.amount_minor }))} total={total} />
        <ul className="mt-3 flex flex-col gap-2 text-[0.8235rem]">
          {purchase.parts.map((p, i) => (
            <li key={p.piggy_bank_id} className="flex items-center gap-2.5 px-1">
              <span className="size-2.5 shrink-0 rounded-full" style={{ background: COLORS[i % COLORS.length] }} />
              <span className="min-w-0 flex-1 truncate">{p.name}</span>
              <span className="tabular-nums">{money(p.amount_minor)}</span>
            </li>
          ))}
        </ul>
        <div className="mt-3 flex gap-4 px-1 text-[0.7647rem]">
          <button disabled={busy} onClick={onEdit} className="text-(--accent)">Change the split</button>
          <button disabled={busy} onClick={() => onSave([])} className="text-muted-foreground">Undo the split</button>
        </div>
      </div>
    )
  }

  // Dragging the handle after part i moves money between parts i and i + 1 only.
  const drag = (i: number) => (e: React.PointerEvent) => {
    e.preventDefault()
    const el = bar.current
    if (!el) return
    ;(e.target as HTMLElement).setPointerCapture(e.pointerId)
    const before = parts.slice(0, i).reduce((a, p) => a + p.minor, 0)
    const pair = parts[i]!.minor + parts[i + 1]!.minor
    const move = (ev: PointerEvent) => {
      const r = el.getBoundingClientRect()
      const at = Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)) * total
      let left = Math.round((at - before) / step) * step
      left = Math.min(pair - min, Math.max(min, left))
      setParts((ps) => ps.map((p, k) => (k === i ? { ...p, minor: left } : k === i + 1 ? { ...p, minor: pair - left } : p)))
    }
    const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
  }
  // A typed amount: the other parts make up the difference, largest first.
  const setAmount = (i: number, want: number) => {
    setParts((ps) => {
      const v = Math.min(total - min * (ps.length - 1), Math.max(min, want))
      let diff = v - ps[i]!.minor
      const out = ps.map((p) => ({ ...p }))
      out[i]!.minor = v
      const others = out.map((_, k) => k).filter((k) => k !== i).sort((a, b) => out[b]!.minor - out[a]!.minor)
      for (const k of others) {
        if (!diff) break
        const take = diff > 0 ? Math.min(diff, out[k]!.minor - min) : diff
        out[k]!.minor -= take
        diff -= take
      }
      return out
    })
  }
  const add = (pig: string) => {
    setAdding(false)
    setParts((ps) => {
      const big = ps.reduce((b, p, k) => (p.minor > ps[b]!.minor ? k : b), 0)
      const half = Math.max(min, Math.round(ps[big]!.minor / 2 / step) * step)
      return [...ps.map((p, k) => (k === big ? { ...p, minor: p.minor - half } : p)), { pig, minor: half }]
    })
  }
  const remove = (i: number) => setParts((ps) => {
    const rest = ps.filter((_, k) => k !== i)
    const big = rest.reduce((b, p, k) => (p.minor > rest[b]!.minor ? k : b), 0)
    return rest.map((p, k) => (k === big ? { ...p, minor: p.minor + ps[i]!.minor } : p))
  })
  const unused = pigs.filter((p) => !parts.some((x) => x.pig === p.id))
  const ready = parts.length >= 2 && parts.reduce((a, p) => a + p.minor, 0) === total

  return (
    <div>
      <p className={label}>Split {money(total)} between</p>
      <Bar parts={parts} total={total} ref={bar} onHandle={drag} />
      <p className="mt-1.5 px-1 text-center text-[0.7059rem] text-muted-foreground">Drag the handles, or tap an amount to type it.</p>
      <ul className="mt-3 flex flex-col gap-1.5 text-[0.8235rem]">
        {parts.map((p, i) => (
          <li key={p.pig} className="flex items-center gap-2.5 rounded-xl border border-border bg-(--bg-surface) py-1.5 pl-3 pr-1.5">
            <span className="size-2.5 shrink-0 rounded-full" style={{ background: COLORS[i % COLORS.length] }} />
            <span className="min-w-0 flex-1 truncate">{name(p.pig)}</span>
            <span className="w-9 shrink-0 text-right text-[0.7059rem] tabular-nums text-muted-foreground">{Math.round((p.minor / total) * 100)}%</span>
            {typing?.i === i ? (
              <input autoFocus inputMode="decimal" value={typing.text} aria-label={`${name(p.pig)} amount`}
                onChange={(e) => setTyping({ i, text: e.target.value })}
                onBlur={() => {
                  const n = Number(typing.text.replace(/[$,\s]/g, ''))
                  if (Number.isFinite(n) && n > 0) setAmount(i, Math.round(n * 100))
                  setTyping(null)
                }}
                onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur() }}
                className="w-24 rounded-lg border border-(--accent) bg-(--bg) px-2 py-1 text-right text-base tabular-nums" />
            ) : (
              <button onClick={() => setTyping({ i, text: (p.minor / 100).toFixed(2) })}
                className="w-24 rounded-lg px-2 py-1 text-right tabular-nums active:bg-(--bg-inset)">{money(p.minor)}</button>
            )}
            <button aria-label={`Remove ${name(p.pig)}`} disabled={parts.length <= 1} onClick={() => remove(i)}
              className="p-1.5 text-muted-foreground disabled:opacity-30"><X className="size-3.5" /></button>
          </li>
        ))}
      </ul>
      {unused.length > 0 && parts.length < MAX_PARTS && (adding ? (
        <div className="mt-2 flex flex-wrap gap-1.5 px-1">
          {unused.map((p) => (
            <button key={p.id} onClick={() => add(p.id)}
              className="rounded-full border border-border bg-(--bg-surface) px-3 py-1.5 text-[0.7647rem] active:bg-(--bg-inset)">{p.name}</button>
          ))}
        </div>
      ) : (
        <button onClick={() => setAdding(true)} className="mt-2 flex items-center gap-1 px-1 text-[0.7647rem] text-(--accent)">
          <Plus className="size-3.5" /> Another piggy bank
        </button>
      ))}
      <Button variant="approve" className="mt-4 h-10 w-full" disabled={busy || !ready}
        onClick={() => onSave(parts.map((p) => ({ piggy_bank_id: p.pig, amount_minor: p.minor })))}>
        {parts.length < 2 ? 'Add another piggy bank to split' : `Split ${parts.length} ways`}
      </Button>
    </div>
  )
}

/** The purchase as one bar, cut into its parts; with ``onHandle``, a draggable handle between each. */
function Bar({ parts, total, onHandle, ref }: {
  parts: Part[]; total: number; onHandle?: (i: number) => (e: React.PointerEvent) => void
  ref?: React.Ref<HTMLDivElement>
}) {
  let at = 0
  return (
    <div ref={ref} className="relative mx-1 h-11 touch-none select-none">
      <div className="flex h-full overflow-hidden rounded-xl">
        {parts.map((p, i) => (
          <div key={p.pig} className="h-full transition-[width] duration-75" style={{ width: `${(p.minor / total) * 100}%`, background: COLORS[i % COLORS.length] }} />
        ))}
      </div>
      {onHandle && parts.slice(0, -1).map((p, i) => {
        at += p.minor
        return (
          <div key={p.pig} role="slider" aria-label={`Between part ${i + 1} and ${i + 2}`} aria-valuemin={0} aria-valuemax={total}
            aria-valuenow={at} tabIndex={0} onPointerDown={onHandle(i)}
            className={cn('absolute top-1/2 flex h-14 w-8 -translate-x-1/2 -translate-y-1/2 cursor-ew-resize items-center justify-center')}
            style={{ left: `${(at / total) * 100}%` }}>
            <span className="h-9 w-2 rounded-full border-2 border-(--bg-surface) bg-(--text) shadow-md" />
          </div>
        )
      })}
    </div>
  )
}
