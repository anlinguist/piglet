// This month's money, in one sheet (home's one money row): when it's tight (the plan asks for more
// than usually comes in, or checking could run short before payday), it leads with ways to make it
// work, each a question for Piglet, rather than warnings; a space's first month (begun partway
// through) says plainly it won't line up yet. Then what's safe to spend until payday (forecast.py:
// the balance day by day and what's coming) and income against the plan (income.py).
import { useState } from 'react'
import { ArrowLeftRight, CalendarClock, CreditCard, MessageSquareText, X } from 'lucide-react'
import { useSheetDrag } from '@/hooks/useSheetDrag'
import type { Forecast, IncomePlan } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'

const day = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString([], { month: 'short', day: 'numeric' })
const weekday = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })
const whole = (m: number, currency: string) => fmtMoney(m, currency, { whole: true })

/** Whether the month is tight: the plan runs over, or checking could run short. */
export const isTight = (income?: IncomePlan | null, forecast?: Forecast | null) =>
  (!!income && income.left_minor < 0) || !!forecast?.short || !!forecast?.card_plans?.some((c) => c.unmet_minor > 0)

export function MoneySheet({ income, forecast: f, solo, onAsk, onClose, onDismissed, closing }: {
  income: IncomePlan | null; forecast: Forecast | null; solo: boolean
  /** a question for Piglet, prefilled */
  onAsk: (question: string) => void
  onClose: () => void; onDismissed: () => void; closing: boolean
}) {
  const drag = useSheetDrag(onDismissed)
  const cur = income?.currency ?? f?.currency ?? 'USD'
  const w = (m: number) => whole(m, cur)
  const month = new Date().toLocaleDateString([], { month: 'long' })
  const we = solo ? 'I' : 'we', our = solo ? 'my' : 'our', us = solo ? 'me' : 'us'
  const tight = isTight(income, f)
  const over = income && income.left_minor < 0 ? -income.left_minor : 0
  // The goal asking for the most a month: easing it this month helps most.
  const payoff = income?.goals.reduce<IncomePlan['goals'][number] | undefined>((a, g) => (!a || g.monthly_minor > a.monthly_minor ? g : a), undefined)

  // Ways to make a tight month work, sized from the numbers; each asks Piglet to propose it.
  const options: { icon: typeof CreditCard; title: string; detail: string; ask: string }[] = []
  // A card plan that needs more than checking can spare before its statement.
  const unmet = f?.card_plans?.find((c) => c.unmet_minor > 0)
  if (unmet) {
    options.push({ icon: CreditCard, title: `Put less toward ${unmet.goal} this month`,
      detail: `About ${w(unmet.unmet_minor)} of it doesn't fit by ${day(unmet.by)}, with what goes on the card`,
      ask: `Just for ${month}, could ${we} put less toward ${unmet.goal}? About ${w(unmet.unmet_minor)} of the plan doesn't fit by ${day(unmet.by)}.` })
  } else if (tight && payoff) {
    options.push({ icon: CreditCard, title: `Put less toward ${payoff.name} this month`,
      detail: `It's ${w(payoff.monthly_minor)} a month; it goes back next month`,
      ask: `Just for ${month}, could ${we} put less toward ${payoff.name}? ${over ? `${our[0]!.toUpperCase() + our.slice(1)} plan is about ${w(over)} over` : 'Money is tight'} this month.` })
  }
  if (tight) {
    options.push({ icon: ArrowLeftRight, title: 'Move money between piggy banks',
      detail: 'Cover what’s over from ones with room left',
      ask: `Help ${us} move money between ${our} piggy banks so ${month} works.` })
  }
  if (f?.short) {
    options.push({ icon: CalendarClock, title: 'Time a payment after payday',
      detail: `Checking could dip around ${day(f.short.date)}`,
      ask: `Checking could run about ${w(f.short.minor)} short around ${day(f.short.date)}. Which payment should ${we} move after payday so it doesn't?` })
  }

  return (
    <div className={`modal-overlay ${closing ? 'modal-overlay--exit' : ''}`} onClick={onClose}>
      <div className={`modal ${closing ? 'modal--exit' : ''}`} onClick={(e) => e.stopPropagation()} {...drag}
        style={{ height: 'min(85vh, calc(var(--vv-h, 100dvh) - 16px))' }}>
        <div className="sheet-handle" />
        <div className="modal-header">
          <h2 className="modal-title">{month}</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}><X className="size-4" /></button>
        </div>
        <div className="modal-body settings px-4 pb-4">
          <div className="pb-1 pt-3 text-center">
            <p className="text-[1.4rem] font-semibold leading-tight">
              {tight ? `${month} is tight` : f ? `${w(f.safe_to_spend_minor)} safe to spend` : income ? `${w(income.left_minor)} left` : month}
            </p>
            <p className="mx-auto mt-1 max-w-xs text-[0.8235rem] text-muted-foreground">
              {income?.first_month
                ? `It's ${our} first month, and it began partway through, so it won't line up yet. Next month is the one to plan around.`
                : tight ? `${over ? `The plan asks for about ${w(over)} more than usually comes in. ` : ''}Here's what could help.`
                : f?.next_payday ? `Until the ${day(f.next_payday)} paycheck, after the bills and card payments due before then.` : ''}
            </p>
          </div>

          {options.length > 0 && (
            <>
              <p className="mb-1.5 mt-4 px-1 font-mono text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground">Ways to make it work</p>
              <ul className="flex flex-col gap-2">
                {options.map((o) => (
                  <li key={o.title}>
                    <button onClick={() => onAsk(o.ask)}
                      className="flex w-full items-center gap-3 rounded-xl border border-border bg-(--bg-surface) px-3.5 py-3 text-left transition-colors active:bg-(--bg-inset)">
                      <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-(--accent-subtle) text-(--accent)"><o.icon className="size-4" /></span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-[0.8824rem]">{o.title}</span>
                        <span className="block text-[0.7059rem] text-muted-foreground">{o.detail}</span>
                      </span>
                      <MessageSquareText className="size-3.5 shrink-0 text-muted-foreground" />
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}

          {f && <SafeToSpend f={f} />}
          {income && <Plan p={income} />}

          <p className="mt-4 px-1 text-[0.7059rem] leading-[1.35] text-muted-foreground">
            Estimates from {our} history: regular paychecks at their usual amount, recurring bills, what’s usually
            paid on each card and everyday spending, plus what {we} told Piglet to expect (a pay change, a commission).
            Tell Piglet when pay changes. Only shared accounts counted in the budget, like the piggy banks.
          </p>
        </div>
        <div className="settings shrink-0 border-t border-border px-4 pb-[max(12px,env(safe-area-inset-bottom))] pt-3">
          <Button variant="approve" className="h-10 w-full gap-2"
            onClick={() => onAsk(tight ? `${month} is tight. What would help most?` : `How are ${we} doing this month?`)}>
            <MessageSquareText className="size-4" /> Ask Piglet about {month}
          </Button>
        </div>
      </div>
    </div>
  )
}

function Section({ title, right, children }: { title: string; right?: string; children: React.ReactNode }) {
  return (
    <>
      <p className="mb-1.5 mt-6 flex justify-between px-1 font-mono text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground">
        <span>{title}</span>{right && <span className="normal-case tracking-normal">{right}</span>}
      </p>
      {children}
    </>
  )
}

/** Safe to spend until payday: the balance day by day and what's coming. */
function SafeToSpend({ f }: { f: Forecast }) {
  const [all, setAll] = useState(false)
  const w = (m: number) => whole(m, f.currency)
  const soon = f.events.filter((e) => e.date <= (f.days[30]?.date ?? '9999'))
  const shown = all ? soon : soon.slice(0, 4)
  return (
    <Section title="Checking, day by day">
      <Chart f={f} />
      <p className="mb-1.5 mt-5 px-1 font-mono text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground">Coming up</p>
      <ul className="settings-group overflow-hidden rounded-xl border border-border bg-(--bg-surface) text-[0.8235rem] [&>li+li]:border-t [&>li+li]:border-border">
        {soon.length === 0 && <li className="px-4 py-2.5 text-muted-foreground">Nothing expected in the next month.</li>}
        {shown.map((e, i) => (
          <li key={i} className="flex items-center justify-between gap-3 px-4 py-2.5">
            <span className="min-w-0"><span className="block truncate">{e.label}</span>
              <span className="block text-[0.7059rem] text-muted-foreground">{weekday(e.date)}{e.plan ? ' · toward the plan, as it fits' : e.kind === 'card' ? ' · due' : ''}{e.expected ? ' · you told Piglet' : ''}</span></span>
            <span className={cn('shrink-0 tabular-nums', e.amount_minor > 0 && 'text-(--accent)')}>
              {e.amount_minor > 0 ? '+' : '−'}{w(Math.abs(e.amount_minor))}
            </span>
          </li>
        ))}
        {soon.length > 4 && (
          <li><button onClick={() => setAll((v) => !v)} className="w-full px-4 py-2.5 text-left text-[0.7647rem] text-(--accent)">
            {all ? 'Show less' : `Show all ${soon.length}`}</button></li>
        )}
      </ul>
    </Section>
  )
}

/** Income against the plan: a usual month in, the piggy banks, other spending and goals out. */
function Plan({ p }: { p: IncomePlan }) {
  const w = (m: number) => whole(m, p.currency)
  const over = p.left_minor < 0
  const rows: [string, string, string?][] = [
    [p.income_is_usual ? 'Income in a usual month' : 'Income this month so far', w(p.usual_income_minor),
      p.income_is_usual ? `${w(p.income_this_month_minor)} so far this month` : undefined],
    ['Piggy banks', `− ${w(p.piggy_banks_minor)}`],
    ...(p.outside_minor ? [['Spending outside piggy banks', `− ${w(p.outside_minor)}`, 'Bills and anything no piggy bank counts'] as [string, string, string]] : []),
    ...p.goals.map((g): [string, string] => [g.name, `− ${w(g.monthly_minor)}`]),
  ]
  return (
    <Section title="Income and plan">
      <ul className="settings-group overflow-hidden rounded-xl border border-border bg-(--bg-surface) text-[0.8235rem] [&>li+li]:border-t [&>li+li]:border-border">
        {rows.map(([k, v, sub]) => (
          <li key={k} className="flex items-center justify-between gap-3 px-4 py-2.5">
            <span className="min-w-0"><span className="block truncate">{k}</span>
              {sub && <span className="block text-[0.7059rem] text-muted-foreground">{sub}</span>}</span>
            <span className="shrink-0 tabular-nums">{v}</span>
          </li>
        ))}
        <li className="flex justify-between px-4 py-2.5 font-semibold">
          <span>{over ? 'Over' : 'Left'}</span><span className="tabular-nums">{w(Math.abs(p.left_minor))}</span>
        </li>
      </ul>
    </Section>
  )
}

/** The checking balance for the next month, as steps (it moves on the days money comes and goes,
 *  and a little each day for everyday spending), with $0 marked and the lowest point before payday.
 *  Drag a finger along it: the line above says that day's balance and what happens on it. */
function Chart({ f }: { f: Forecast }) {
  const [at, setAt] = useState<number | null>(null)
  const pts = f.days.slice(0, 31)
  const vals = pts.map((d) => d.balance_minor)
  const lo = Math.min(0, ...vals), hi = Math.max(0, ...vals)
  // Room above the highest point for its label, and a little below the lowest.
  const top = hi + (hi - lo || 1) * 0.22, bottom = lo - (hi - lo || 1) * 0.06
  const W = 300, H = 100
  const x = (i: number) => (i / (pts.length - 1)) * W
  const y = (v: number) => H - ((v - bottom) / (top - bottom)) * H
  let d = `M0 ${y(vals[0]!).toFixed(1)}`
  for (let i = 1; i < pts.length; i++) d += ` H${x(i).toFixed(1)} V${y(vals[i]!).toFixed(1)}`
  const w = (m: number) => (m < 0 ? '−' : '') + whole(Math.abs(m), f.currency)
  const low = pts.findIndex((p) => p.date === f.lowest.date)
  const byDay: Record<string, Forecast['events']> = {}
  for (const e of f.events) (byDay[e.date] ??= []).push(e)
  const pick = (e: React.PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect()
    setAt(Math.round(Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)) * (pts.length - 1)))
  }
  const sel = at != null ? pts[at]! : null
  const events = sel ? byDay[sel.date] ?? [] : []
  const mid = pts[Math.floor(pts.length / 2)]!
  return (
    <div className="px-1">
      {/* What the line says: the day under your finger, else the lowest point before payday. */}
      {/* Room for a day and three of its items, so the chart doesn't jump as you drag. */}
      <div className="mb-2 min-h-[5.2rem] text-[0.8235rem] leading-snug" aria-live="polite">
        {sel ? (
          <>
            <p className="tabular-nums"><span className="text-muted-foreground">{weekday(sel.date)} · </span>
              <span className={cn('font-semibold', sel.balance_minor < 0 && 'text-(--danger)')}>{w(sel.balance_minor)}</span></p>
            {events.length ? (
              <ul className="mt-0.5 text-[0.7059rem] text-muted-foreground">
                {events.slice(0, 3).map((e, i) => (
                  <li key={i} className="flex justify-between gap-3">
                    <span className="min-w-0 truncate">{e.label}</span>
                    <span className={cn('shrink-0 tabular-nums', e.amount_minor > 0 && 'text-(--accent)')}>
                      {e.amount_minor > 0 ? '+' : '−'}{whole(Math.abs(e.amount_minor), f.currency)}</span>
                  </li>
                ))}
                {events.length > 3 && <li>+ {events.length - 3} more</li>}
              </ul>
            ) : (
              <p className="text-[0.7059rem] text-muted-foreground">Just everyday spending (about {whole(f.everyday_per_day_minor, f.currency)} a day)</p>
            )}
          </>
        ) : (
          <>
            <p className="tabular-nums"><span className="text-muted-foreground">Lowest before payday · </span>
              <span className={cn('font-semibold', f.lowest.balance_minor < 0 && 'text-(--danger)')}>{w(f.lowest.balance_minor)}</span>
              <span className="text-muted-foreground"> on {day(f.lowest.date)}</span></p>
            <p className="text-[0.7059rem] text-muted-foreground">Touch or drag along the chart to see any day.</p>
          </>
        )}
      </div>
      <div className="relative h-32 touch-none select-none" style={{ WebkitUserSelect: 'none' }}
        onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); pick(e) }}
        // A mouse just hovering shows the day too; a finger drags.
        onPointerMove={(e) => { pick(e) }}
        // The day stays picked after you lift your finger, so its details can be read.
        onTouchStart={(e) => e.stopPropagation()} onTouchMove={(e) => e.stopPropagation()} onTouchEnd={(e) => e.stopPropagation()}>
        <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="absolute inset-0 h-full w-full text-(--accent)" role="img"
          aria-label={`Checking from ${w(f.start_minor)} today; lowest ${w(f.lowest.balance_minor)} on ${day(f.lowest.date)}`}>
          <line x1={0} x2={W} y1={y(0)} y2={y(0)} stroke="var(--text-muted)" strokeWidth={1} opacity={0.5} strokeDasharray="3 3" vectorEffect="non-scaling-stroke" />
          <path d={`${d} V${y(0)} H0 Z`} fill="currentColor" opacity={0.1} />
          <path d={d} fill="none" stroke="currentColor" strokeWidth={2} vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
          {sel && <line x1={x(at!)} x2={x(at!)} y1={0} y2={H} stroke="var(--text)" strokeWidth={1} opacity={0.4} vectorEffect="non-scaling-stroke" />}
        </svg>
        {/* $0 and the top, labeled at the right edge. */}
        <span className="pointer-events-none absolute right-0 -translate-y-full pb-0.5 text-[0.6471rem] tabular-nums text-muted-foreground" style={{ top: `${(y(0) / H) * 100}%` }}>$0</span>
        {hi > 0 && <span className="pointer-events-none absolute right-0 top-0 text-[0.6471rem] tabular-nums text-muted-foreground">{w(hi)}</span>}
        {(sel ? [at!] : low >= 0 ? [low] : []).map((i) => (
          <span key={i} aria-hidden className={cn('pointer-events-none absolute size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-(--bg-elevated)',
            vals[i]! < 0 ? 'bg-(--danger)' : 'bg-(--accent)')}
            style={{ left: `${(x(i) / W) * 100}%`, top: `${(y(vals[i]!) / H) * 100}%` }} />
        ))}
      </div>
      <div className="mt-1 flex justify-between text-[0.7059rem] tabular-nums text-muted-foreground">
        <span>Today</span><span>{day(mid.date)}</span><span>{day(pts[pts.length - 1]!.date)}</span>
      </div>
    </div>
  )
}
