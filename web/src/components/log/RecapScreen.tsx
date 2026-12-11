// The monthly recap, full screen: one page per piggy bank (a happy wiggle if it came in under, a
// wobble if it went over, and where its leftovers go), then the totals, then the refill for the
// new month. Tap anywhere to go on. Opened from the recap entry in the log or its notification.
import { useEffect, useState } from 'react'
import { X } from 'lucide-react'
import { getRecap, type Recap } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { cn } from '@/lib/utils'
import { PigSide } from './PiggyBanks'

const monthName = (m: string) => new Date(`${m}-15T12:00:00`).toLocaleDateString([], { month: 'long' })

export function RecapScreen({ month, onClose }: { month: string; onClose: () => void }) {
  const [recap, setRecap] = useState<Recap | null | 'error'>(null)
  const [page, setPage] = useState(0)
  useEffect(() => { void getRecap(month).then(setRecap, () => setRecap('error')) }, [month])
  if (recap === null || recap === 'error') {
    return (
      <div className="recap-screen items-center justify-center" onClick={onClose}>
        <p className="text-sm text-muted-foreground">{recap === 'error' ? 'Couldn’t load the recap.' : 'Loading…'}</p>
      </div>
    )
  }
  const pigs = recap.piggy_banks
  const pages = pigs.length + 2  // each pig, the totals, the refill
  const money = (m: number) => fmtMoney(m, recap.currency, { whole: true })
  const was = monthName(recap.month), next = monthName(recap.next_month)
  const advance = () => (page + 1 < pages ? setPage(page + 1) : onClose())
  return (
    <div className="recap-screen" onClick={advance} role="dialog" aria-label={`${was} recap`}>
      <div className="flex items-center gap-1.5">
        {Array.from({ length: pages }, (_, i) => (
          <span key={i} className={cn('h-1 flex-1 rounded-full', i <= page ? 'bg-(--accent)' : 'bg-(--border)')} />
        ))}
        <button className="ml-2 rounded-full p-1 text-muted-foreground" aria-label="Close"
          onClick={(e) => { e.stopPropagation(); onClose() }}><X className="size-5" /></button>
      </div>
      <p className="mt-3 font-mono text-[0.6471rem] font-semibold uppercase tracking-widest text-muted-foreground">{was} recap</p>

      <div key={page} className="flex flex-1 flex-col items-center justify-center text-center" style={{ animation: 'modal-fade-in .25s ease-out both' }}>
        {page < pigs.length ? <PigPage p={pigs[page]!} money={money} next={next} />
          : page === pigs.length ? <Totals recap={recap} money={money} was={was} next={next} />
          : <Refill recap={recap} money={money} next={next} />}
      </div>
      <p className="text-center text-[0.7059rem] text-muted-foreground">{page + 1 < pages ? 'Tap to continue' : 'Tap to finish'}</p>
    </div>
  )
}

function PigPage({ p, money, next }: { p: Recap['piggy_banks'][number]; money: (m: number) => string; next: string }) {
  const over = p.outcome === 'over'
  const fill = over ? 1 : p.available_minor > 0 ? Math.max(0, p.left_minor / p.available_minor) : 0
  const where = over ? `Nothing comes out of ${next}.`
    : p.left_minor === 0 ? 'Spent right to the last dollar.'
    : p.leftover === 'rollover' ? `${money(p.left_minor)} rolls into ${next}.`
    : p.leftover === 'put_toward' && p.leftover_to ? `Put ${money(p.left_minor)} toward ${p.leftover_to}.`
    : `It starts fresh in ${next}.`
  return (
    <>
      <div className={over ? 'pig-wobble' : p.outcome === 'under' ? 'pig-wiggle' : undefined}>
        <PigSide fill={fill} tone={over ? 'danger' : 'accent'} className="w-56" />
      </div>
      <p className="mt-5 font-display text-2xl text-(--brand)">{p.name}</p>
      <p className={cn('mt-1 text-[1.8rem] font-semibold tabular-nums', over && 'text-(--danger)')}>
        {over ? `${money(-p.left_minor)} over` : `${money(p.left_minor)} left`}
      </p>
      <p className="text-[0.8235rem] text-muted-foreground">spent {money(p.spent_minor)} of {money(p.available_minor)}</p>
      <p className="mt-4 max-w-xs text-[0.9412rem]">{where}</p>
    </>
  )
}

function Totals({ recap, money, was, next }: { recap: Recap; money: (m: number) => string; was: string; next: string }) {
  const over = recap.piggy_banks.filter((p) => p.outcome === 'over')
  return (
    <>
      <p className="font-display text-3xl text-(--brand)">{was}, all in</p>
      <p className="mt-4 text-[2rem] font-semibold tabular-nums">{money(recap.left_minor)} left</p>
      <ul className="mt-4 space-y-1.5 text-[0.9412rem]">
        {recap.rolled_over_minor > 0 && <li>{money(recap.rolled_over_minor)} rolls into {next}</li>}
        {recap.put_toward.map((t) => <li key={t.to}>{money(t.minor)} toward {t.to}</li>)}
        {over.length > 0
          ? <li className="text-(--danger)">{over.map((p) => `${p.name} over by ${money(-p.left_minor)}`).join(', ')}</li>
          : <li>Nothing went over</li>}
      </ul>
    </>
  )
}

function Refill({ recap, money, next }: { recap: Recap; money: (m: number) => string; next: string }) {
  const total = recap.refill.reduce((s, p) => s + p.available_minor, 0)
  const coins = Math.min(8, Math.max(3, recap.refill.length))
  const shown = useCountUp(total, 450, 500 + coins * 320)  // in step with the coins and the fill
  return (
    <>
      <p className="font-display text-3xl text-(--brand)">{next} is full again</p>
      <PigSide fill={1} tone="accent" animated coins={coins} slow className="mt-4 w-64" />
      <p className="mt-2 text-[2.2rem] font-semibold tabular-nums">{money(shown)}</p>
      <p className="text-[0.8235rem] text-muted-foreground">across {recap.refill.length} piggy bank{recap.refill.length === 1 ? '' : 's'}</p>
    </>
  )
}

/** 0 → ``target`` after ``delay`` ms over ``ms``, easing out (fast at first, settling at the end). */
function useCountUp(target: number, delay: number, ms: number): number {
  const [value, setValue] = useState(0)
  useEffect(() => {
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) { setValue(target); return }
    let frame = 0
    const start = performance.now() + delay
    const tick = (t: number) => {
      const k = Math.min(1, Math.max(0, (t - start) / ms))
      setValue(Math.round(target * (1 - (1 - k) ** 3) / 100) * 100)  // whole dollars as it climbs
      if (k < 1) frame = requestAnimationFrame(tick)
      else setValue(target)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [target, delay, ms])
  return value
}
