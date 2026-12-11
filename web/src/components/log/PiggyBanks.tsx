// This month's piggy banks (shared, in-budget accounts only, so everyone in the space sees the
// same numbers). Each pig drains as purchases come in and turns red when it's over. Tap one for
// its details. ``PiggyHome`` is the home screen (every piggy bank in a grid, under the quiet "to
// sort" and Subscriptions & bills rows). Each pig's drawing carries ``data-pig-id`` so
// Home can move them as it switches to and from the log (lib/fly.ts).
// How you view them is yours (piggy_views.py): by month, or a week or pay period's share of
// what's left. A quiet switch by the month line flips between Month and Week (or Mine, once
// you've set views up with Piglet); a tile with a week or pay period lens shows that lens's left
// and drains by its share.
// The order is yours too (piggy_views.in_order): long-press a pig to pick it up and drag it
// somewhere else (hooks/useGridReorder.ts), or press Alt + an arrow key on a focused one. Nobody
// else's home changes.
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { ArrowLeftRight, ChevronRight, CircleAlert, Coins, CreditCard, Lock, Repeat, Wallet } from 'lucide-react'
import type { Forecast, GoalInfo, GoalPool, PiggyBanks as Status, PiggyBankRow, PiggyLensRow } from '@/lib/api'
import { monthlyTotal, type Recurring } from './SubscriptionsSheet'
import { isTight } from './MoneySheet'
import { fmtMoney } from '@/lib/money'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { useGridReorder } from '@/hooks/useGridReorder'

/** "Left" or "over", as every pig says it. */
const leftText = (p: Pick<PiggyBankRow, 'left_minor'>, currency: string) => p.left_minor < 0
  ? `${fmtMoney(-p.left_minor, currency, { whole: true })} over` : `${fmtMoney(p.left_minor, currency, { whole: true })} left`

/** A budget pig's colour as it drains: the brand pink while it's over HEAT_FROM full, then darker
 *  and redder the emptier it gets, all the way to red at empty; red when it's over. One rule for
 *  the pig and its amount, so there's no separate "low" colour. Goals don't use it (their fill is
 *  progress, not money running out). */
const HEAT_FROM = 0.6
export const heatOf = (fill: number) => Math.max(0, Math.min(1, (HEAT_FROM - fill) / HEAT_FROM))
export function heatColor(fill: number, over: boolean): string {
  if (over) return 'var(--danger)'
  const t = Math.round(heatOf(fill) * 100)
  return t === 0 ? 'var(--accent)' : `color-mix(in oklab, var(--danger) ${t}%, var(--accent))`
}
/** The amount under a budget pig: the usual text colour until the pig starts to darken, then its colour. */
export const heatText = (fill: number, over: boolean): string | undefined =>
  over || heatOf(fill) > 0 ? heatColor(fill, over) : undefined

/** A number that counts to its new value (Week ↔ Month) instead of jumping: whole dollars tick by
 *  over about half a second. Its first value shows as is; reduced motion jumps straight there. */
function useCountTo(value: number, ms = 520): number {
  const [shown, setShown] = useState(value)
  const from = useRef(value)
  useEffect(() => {
    const start = from.current
    if (start === value || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
      from.current = value; setShown(value); return
    }
    const t0 = performance.now()
    let frame = 0
    const tick = (now: number) => {
      const k = Math.min(1, (now - t0) / ms)
      const eased = 1 - Math.pow(1 - k, 3)
      const v = Math.round(start + (value - start) * eased)
      from.current = v
      setShown(v)
      if (k < 1) frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [value, ms])
  return shown
}

function LeftAmount({ left, currency, fill }: { left: number; currency: string; fill: number }) {
  const shown = useCountTo(left)
  return <span data-mode-enter style={{ color: heatText(fill, left < 0) }}
    className="mt-auto w-full truncate whitespace-nowrap pt-1 text-[1.0588rem] font-semibold tabular-nums text-foreground transition-colors duration-500 motion-reduce:transition-none">
    {leftText({ left_minor: shown }, currency)}</span>
}

/** "this week", "this paycheck", "this month": a goal's lens window. */
export const goalLensWord = (lens: string) => lens === 'week' ? 'this week' : lens === 'pay_period' ? 'this paycheck' : 'this month'

/** What a goal's progress is called: set aside (from a pool), paid (down) or nothing (saved in its account). */

/** A goal's color: savings are gold (piglet.css --gold), pay-downs the rose of their tinted card. */
export const goalColor = (g: Pick<GoalInfo, 'kind'>) => (g.kind === 'save' ? 'var(--gold)' : 'var(--accent)')

/** A pay-down goal: a ring that fills toward "paid off" (fuller is always better), with how much
 *  is paid in the middle. A pig would be confusing here: budgets' pigs drain as money goes out. */
export function GoalRing({ g, pigId, className, size = 'tile' }: { g: GoalInfo; pigId?: string; className?: string; size?: 'tile' | 'sheet' }) {
  const pct = g.total_minor > 0 ? Math.max(0, Math.min(1, g.progress_shown_minor / g.total_minor)) : 0
  // The sheet's ring fills from empty once the sheet has slid up, counting its percent with it.
  const sheet = size === 'sheet'
  const [k, setK] = useState(sheet ? 0 : pct)
  useEffect(() => {
    if (!sheet) { setK(pct); return }
    const t = setTimeout(() => setK(pct), 450)
    return () => clearTimeout(t)
  }, [pct, sheet])
  const shownPct = useCountTo(Math.round(k * 100), sheet ? 1200 : 520)
  const r = 26, c = 2 * Math.PI * r
  return (
    <svg viewBox="0 0 64 64" className={cn('aspect-square', className)} data-pig-id={pigId} role="img"
      aria-label={`${Math.round(pct * 100)}% paid off`}>
      <circle cx="32" cy="32" r={r} fill="none" stroke="var(--accent)" strokeWidth="7" opacity={0.18} />
      <circle cx="32" cy="32" r={r} fill="none" stroke="var(--accent)" strokeWidth="7" strokeLinecap="round"
        strokeDasharray={c} strokeDashoffset={c * (1 - k)} transform="rotate(-90 32 32)"
        className={cn('transition-[stroke-dashoffset] ease-out motion-reduce:transition-none', sheet ? 'duration-[1200ms]' : 'duration-700')} />
      <text x="32" y={size === 'tile' ? 33 : 32} textAnchor="middle" dominantBaseline="middle" fill="currentColor"
        className="text-foreground" style={{ fontSize: 15, fontWeight: 650 }}>{g.reached ? '✓' : `${shownPct}%`}</text>
      <text x="32" y="45" textAnchor="middle" fill="currentColor" className="text-muted-foreground" style={{ fontSize: 7.5 }}>
        {g.reached ? 'paid off' : 'paid'}</text>
    </svg>
  )
}

/** The corner badge that says what kind of piggy bank a goal is ("Paying down", "Saving"). */
function GoalBadge({ g }: { g: GoalInfo }) {
  const pay = g.kind === 'pay_down'
  const Icon = pay ? CreditCard : Coins
  return (
    // Icon only: the ring (paying down) or the coin pig (saving) already says which kind it is.
    <span className="goal-badge absolute right-2 top-2 flex items-center gap-1 rounded-full p-1"
      aria-label={`${pay ? 'Paying down' : 'Saving'}${g.private ? ', only you see this' : ''}`} title={pay ? 'Paying down' : 'Saving'}>
      {g.private && <Lock className="size-2.5" aria-hidden />}
      <Icon className="size-3" aria-hidden />
    </span>
  )
}

/** What's still to do and what's done, without making anyone do the subtraction. */
const goalLeft = (g: GoalInfo) => Math.max(0, g.total_minor - g.progress_shown_minor)
const goalPct = (g: GoalInfo) => (g.total_minor > 0 ? Math.min(100, Math.round((g.progress_shown_minor / g.total_minor) * 100)) : 0)
const doneWord = (g: GoalInfo) => (g.pool ? 'set aside' : 'saved')

/** The sheet's headline: a debt says what's left to pay ("$1,286 left to pay"), savings what's in
 *  ("$1,240 saved" / "set aside"). */
export const goalOf = (g: GoalInfo, whole = true) => {
  const m = (x: number) => fmtMoney(x, g.currency, { whole })
  // A card's plan: what's owed on it now, new purchases and all (goals.py, "Card payoff plans").
  if (g.plan) return g.reached ? 'Paid off' : `${m(Math.max(0, g.balance_minor))} owed`
  if (g.kind === 'pay_down') return g.reached ? 'Paid off' : `${m(goalLeft(g))} left to pay`
  return `${m(g.progress_shown_minor)} ${doneWord(g)}`
}
/** The line under it: the other half, and how far along ("$3,329 paid so far · 72%", "$1,760 to go · 41%"). */
export const goalSub = (g: GoalInfo) => {
  const m = (x: number) => fmtMoney(x, g.currency, { whole: true })
  const since = g.plan?.since_statement
  if (since && !g.reached) {
    const d = new Date(`${since.date}T12:00:00`).toLocaleDateString([], { month: 'short', day: 'numeric' })
    return since.down_minor >= 0 ? `Down ${m(since.down_minor)} since the ${d} statement · ${goalPct(g)}%`
      : `Up ${m(-since.down_minor)} since the ${d} statement`
  }
  if (g.kind === 'pay_down') return `${m(g.progress_shown_minor)} paid so far · ${goalPct(g)}%`
  return g.reached ? `${m(g.total_minor)} goal reached` : `${m(goalLeft(g))} to go · ${goalPct(g)}%`
}

/** A pool goal whose pool is short: what its set-aside is actually backed by. */
export const goalCovered = (g: GoalInfo): number | null => g.pool && g.pool.short_minor > 0 ? g.pool.covered_minor : null

/** A goal tile's numbers: what this week / paycheck / month asks for (or "On track" once it's in),
 *  over the progress line, which is always there. No date: the progress is the headline. When the
 *  pool is short of what's set aside, that comes first instead: "Short $540", never "On track". */
function GoalAmount({ g }: { g: GoalInfo }) {
  const ask = g.period ? Math.max(0, g.period.left_minor) : 0
  const askShown = useCountTo(ask)
  const prog = useCountTo(g.progress_shown_minor)
  const word = g.period ? goalLensWord(g.period.lens) : ''
  const cur = g.currency
  // The tile's progress line, counting as the numbers change: a debt shows what's left, savings what's in.
  const left = useCountTo(goalLeft(g))
  const owed = useCountTo(Math.max(0, g.balance_minor))
  const line = g.plan
    ? (g.reached ? 'Paid off' : `${fmtMoney(owed, cur, { whole: true })} owed`)
    : g.kind === 'pay_down'
    ? (g.reached ? 'Paid off' : `${fmtMoney(left, cur, { whole: true })} left`)
    : `${fmtMoney(prog, cur, { whole: true })} ${doneWord(g)}`
  const covered = goalCovered(g)
  const short = covered != null && g.pool ? g.pool.held_minor - covered : 0
  // One short line in big type (it never wraps, so every tile in the grid stays the same height),
  // with the period and the progress in the small line under it.
  const verb = g.kind === 'pay_down' ? 'Pay' : g.pool ? 'Set aside' : 'Add'
  const plan = g.plan
  // A plan with an amount counts from where it began; without one, this cycle against what the date takes.
  const down = useCountTo(plan ? (plan.to_date ? plan.to_date.down_minor : plan.cycle.down_minor) : 0)
  const of = plan ? (plan.to_date ? plan.to_date.expected_minor : plan.amount_minor) : 0
  if (g.waiting_for && !g.reached) {  // its turn comes after an earlier goal in the funding order
    return <>
      <span data-mode-enter className="mt-auto w-full truncate whitespace-nowrap pt-1 text-[1.0588rem] font-semibold text-muted-foreground">Waiting</span>
      <TileNote>after {g.waiting_for.name}</TileNote>
    </>
  }
  if (plan && plan.amount_minor && !g.reached) {  // a card's plan: this cycle's net reduction against it
    return <>
      <span data-mode-enter className="mt-auto w-full truncate whitespace-nowrap pt-1 text-[1.0588rem] font-semibold tabular-nums text-foreground">
        {down >= 0 ? `Down ${fmtMoney(down, cur, { whole: true })}` : `Up ${fmtMoney(-down, cur, { whole: true })}`}</span>
      <TileNote>of {fmtMoney(of, cur, { whole: true })} · {line}</TileNote>
    </>
  }
  const big = short > 0 ? `Short ${fmtMoney(short, cur, { whole: true })}`
    : g.reached ? 'Done' : !g.period ? line : ask > 0 ? `${verb} ${fmtMoney(askShown, cur, { whole: true })}`
    : 'On track'
  const small = g.reached || short > 0 || !g.period ? (g.period || g.reached || short > 0 ? line : '')
    : ask > 0 ? `${word} · ${line}` : line
  return <>
    <span data-mode-enter className={cn('mt-auto w-full truncate whitespace-nowrap pt-1 text-[1.0588rem] font-semibold tabular-nums transition-colors duration-500',
      short > 0 ? 'text-(--warning)' : g.kind === 'save' ? 'text-(--gold-ink)' : 'text-foreground')}>{big}</span>
    <TileNote>{small}</TileNote>
  </>
}

/** The small line under a tile's amount. Always there, empty or not, so tiles side by side match. */
function TileNote({ children }: { children?: React.ReactNode }) {
  return <span data-mode-enter className="block h-[1.3em] w-full truncate text-[0.6471rem] leading-[1.3] tabular-nums text-muted-foreground">{children || '\u00a0'}</span>
}

/** "October · 12 days to go" over the grid (just the month name for another month). */
function monthLine(month: string): string {
  const [y, m] = month.split('-').map(Number) as [number, number]
  const name = new Date(y, m - 1, 15).toLocaleDateString([], { month: 'long' })
  const now = new Date()
  if (now.getFullYear() !== y || now.getMonth() !== m - 1) return name
  const left = new Date(y, m, 0).getDate() - now.getDate()
  return left === 0 ? `${name} · last day` : `${name} · ${left} ${left === 1 ? 'day' : 'days'} to go`
}

const shortDate = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })
const dayAfter = (iso: string) => {
  const d = new Date(`${iso}T12:00:00`)
  d.setDate(d.getDate() + 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

/** "This week · 4 days left", "This pay period · until Fri Oct 24" (the next payday), or, when
 *  the period runs past the month, "· through Sat Oct 31" (a new month starts its own share). */
export function lensLine(v: { lens: string; days_left?: number; end?: string; next_payday?: string | null }): string | null {
  if (v.lens === 'week') {
    const n = v.days_left ?? 0
    return n <= 1 ? 'This week · last day' : `This week · ${n} days left`
  }
  if (v.lens === 'pay_period' && v.end) {
    return v.next_payday && dayAfter(v.end) === v.next_payday
      ? `This pay period · until ${shortDate(v.next_payday)}` : `This pay period · through ${shortDate(v.end)}`
  }
  return null
}

/** "this week", "this paycheck", "this month": a tile's own lens when they're mixed. */
const lensLabel = (v: PiggyLensRow | null | undefined) => !v ? 'this month' : v.lens === 'week' ? 'this week' : 'this paycheck'

/** The numbers a tile shows: its lens's share and what's left of it, or the month's. */
export const asShown = (p: PiggyBankRow): PiggyBankRow => p.view
  ? { ...p, available_minor: p.view.share_minor, left_minor: p.view.left_minor, spent_minor: p.view.spent_minor } : p

/** Which way you're looking: Month, or the other one (Week, or Mine once you have views). */
export type PigChoice = 'month' | 'alt'

/** A tile's handlers: the reorder ones (long-press, Alt+arrows) when reordering is on, and Enter or
 *  Space opening it, as a <button> would. */
function tileKeys(bound: Record<string, unknown> | null) {
  const own = bound?.onKeyDown as ((e: React.KeyboardEvent) => void) | undefined
  return {
    ...(bound ?? {}),
    onKeyDown: (e: React.KeyboardEvent<HTMLElement>) => {
      own?.(e)
      if (e.defaultPrevented || e.altKey) return
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.currentTarget.click() }
    },
  }
}

/** Month or the other view, with a thumb that slides to the one you pick. */
function ViewSwitch({ choice, alt, onChoose }: { choice: PigChoice; alt: string; onChoose: (c: PigChoice) => void }) {
  const box = useRef<HTMLDivElement>(null)
  const [thumb, setThumb] = useState<{ left: number; width: number } | null>(null)
  useLayoutEffect(() => {
    const el = box.current?.querySelector<HTMLElement>(`[data-choice="${choice}"]`)
    if (el) setThumb({ left: el.offsetLeft, width: el.offsetWidth })
  }, [choice, alt])
  return (
    <div ref={box} role="radiogroup" aria-label="View piggy banks by"
      className="relative flex shrink-0 rounded-full border border-border bg-(--bg-surface)/60 p-0.5 text-[0.6471rem]">
      {thumb && (
        <span aria-hidden className="absolute inset-y-0.5 rounded-full bg-(--accent-subtle) transition-[left,width] duration-300 ease-[cubic-bezier(.2,.8,.2,1)] motion-reduce:transition-none"
          style={{ left: thumb.left, width: thumb.width }} />
      )}
      {(['alt', 'month'] as const).map((c) => (
        <button key={c} type="button" role="radio" aria-checked={choice === c} data-choice={c} onClick={() => onChoose(c)}
          className={cn('relative rounded-full px-2.5 py-0.5 transition-colors duration-300',
            choice === c ? 'font-semibold text-(--accent)' : 'text-muted-foreground')}>
          {c === 'month' ? 'Month' : alt}
        </button>
      ))}
    </div>
  )
}

/** The home screen: every piggy bank this month, big, in a calm grid (two across on a phone,
 *  more on wider screens), under the quiet rows for purchases to sort and Subscriptions & bills. */
export function PiggyHome({ status, recurring, onOpen, onSort, onSubscriptions, forecast, onMoney, onRebalance, choice, onChoose, onReorder }: {
  status: Status; recurring: Recurring | null; onOpen: (pig: PiggyBankRow) => void
  onSort: () => void; onSubscriptions: () => void
  /** this month's money (MoneySheet): safe to spend until payday, and income against the plan */
  forecast?: Forecast | null; onMoney?: () => void
  /** a pool is short (its goals hold more than its accounts have): ask Piglet to rebalance */
  onRebalance?: (pool: GoalPool) => void
  choice?: PigChoice; onChoose?: (c: PigChoice) => void
  /** your new order of the piggy banks (absent: they can't be moved, e.g. the copy under a conversation) */
  onReorder?: (ids: string[]) => void
}) {
  const cur = status.currency
  const toSort = status.to_sort?.count ?? 0
  const view = status.view
  const mixed = view?.lens === 'mixed'
  const line = (view && lensLine(view)) ?? monthLine(status.month)
  const alt = view?.saved ? 'Mine' : 'Week'
  const isThisMonth = view ? view.today.slice(0, 7) === status.month : true
  const [said, setSaid] = useState('')
  const short = status.pools?.find((p) => p.short_minor > 0)
  const reorder = useGridReorder({
    ids: status.piggy_banks.map((p) => p.id), enabled: !!onReorder,
    onReorder: (ids, moved) => {
      onReorder?.(ids)
      const name = status.piggy_banks.find((p) => p.id === moved)?.name
      setSaid(`${name ?? 'Piggy bank'} moved to ${ids.indexOf(moved) + 1} of ${ids.length}`)
    },
  })
  return (
    <div className="mx-auto w-full max-w-3xl px-4 pb-6 pt-4 lg:max-w-5xl lg:px-8 font-(family-name:--font) tracking-normal">
      <div data-mode-enter className="mb-3 flex items-center justify-between gap-3 px-1">
        <h2 className="min-w-0 truncate font-(family-name:--font) text-[0.7059rem] font-semibold tracking-normal text-muted-foreground">{line}</h2>
        {onChoose && isThisMonth && (
          <ViewSwitch choice={choice ?? 'month'} alt={alt} onChoose={onChoose} />
        )}
      </div>
      <div data-mode-enter className="mb-4 flex flex-col overflow-hidden rounded-xl border border-border bg-(--bg-surface)/60 text-[0.7647rem] [&>*+*]:border-t [&>*+*]:border-border">
        {toSort > 0 && (
          <QuietRow icon={ArrowLeftRight} onClick={onSort}
            label={`${toSort} ${toSort === 1 ? 'purchase' : 'purchases'} to sort`}
            detail={status.to_sort.minor ? fmtMoney(status.to_sort.minor, cur, { whole: true }) : undefined} />
        )}
        {onMoney && (forecast || status.income) && (
          // One calm line: a tight month offers ways to make it work in its sheet, not alarms here.
          <QuietRow icon={Wallet} onClick={onMoney} label="Money this month"
            detail={isTight(status.income, forecast) ? 'Tight · ways to help'
              : forecast ? `${fmtMoney(forecast.safe_to_spend_minor, cur, { whole: true })} safe to spend`
              : `${fmtMoney(status.income!.left_minor, cur, { whole: true })} left`}
            tone={isTight(status.income, forecast) ? 'accent' : undefined} />
        )}
        <QuietRow icon={Repeat} onClick={onSubscriptions} label="Subscriptions & bills" detail={subscriptionsDetail(recurring)} />
      </div>
      {short && (
        // One quiet line when a pool you can see is short: tap it for a (prefilled, unsent) question to Piglet.
        <button data-mode-enter onClick={() => onRebalance?.(short)} disabled={!onRebalance}
          className="mb-3 flex w-full items-start gap-2 rounded-lg px-1 text-left text-[0.7647rem] leading-snug text-muted-foreground">
          <CircleAlert className="mt-[0.1rem] size-3.5 shrink-0 text-(--warning)" aria-hidden />
          <span className="min-w-0 flex-1">
            {shortLine(short)}{onRebalance && <span className="text-(--accent)"> · Rebalance</span>}
          </span>
        </button>
      )}
      <ul ref={(el) => { reorder.grid.current = el }} className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4" aria-label="Piggy banks">
        {status.piggy_banks.map((p) => {
          const shown = asShown(p)
          const g = p.goal
          const tone = g ? 'accent' : toneOf(shown)
          return (
            <li key={p.id} data-reorder-id={p.id} className="relative flex">
              {/* A div acting as a button, not a <button>: iOS won't start a text selection inside a
                  button, and that selection is what gives the long-press its haptic tick. */}
              <div role="button" tabIndex={0} data-goal={g ? (g.kind === 'pay_down' ? 'pay' : 'save') : undefined} onClick={() => onOpen(p)} {...tileKeys(onReorder ? reorder.bind(p.id) : null)}
                aria-keyshortcuts={onReorder ? 'Alt+ArrowLeft Alt+ArrowRight' : undefined}
                aria-label={g ? `${p.name}, ${g.kind === 'save' ? 'savings' : 'pay-down'} goal${g.private ? ', only you see it' : ''}` : undefined}
                className="pig-tile relative flex w-full cursor-pointer flex-col items-center rounded-2xl border border-border bg-(--bg-surface) px-3 pb-3.5 pt-4 text-center transition-transform active:scale-[0.97] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--accent)">
                {g && <GoalBadge g={g} />}
                {g?.kind === 'pay_down'
                  ? <GoalRing g={g} pigId={p.id} className="h-[3.6rem]" />
                  : <PigSide fill={g ? g.fill : fillOf(shown)} tone={tone} heat={!g} color={g ? goalColor(g) : undefined}
                      coin={!!g} pigId={p.id} className={g ? 'w-[5.25rem] -mt-[0.21rem]' : 'w-[5.25rem]'} />}
                <span data-mode-enter className="mt-2 line-clamp-2 w-full break-words text-[0.8235rem] leading-tight text-muted-foreground">{p.name}</span>
                {g ? <GoalAmount g={g} /> : <>
                  <LeftAmount left={shown.left_minor} currency={cur} fill={fillOf(shown)} />
                  <TileNote>{mixed ? lensLabel(p.view) : ''}</TileNote>
                </>}
              </div>
            </li>
          )
        })}
      </ul>
      <p className="sr-only" aria-live="polite">{said}</p>
    </div>
  )
}

/** "You've set aside $4,000 but $3,200 is in your accounts". */
export const shortLine = (p: GoalPool) =>
  `You've set aside ${fmtMoney(p.set_aside_minor, p.currency, { whole: true })} but ${fmtMoney(Math.max(0, p.balance_minor), p.currency, { whole: true })} is in your ${p.key === 'mine' ? 'own ' : ''}accounts`

/** Banks are connected but there are no piggy banks yet: the empty pig, one line and one button. */
export function PiggyHomeEmpty({ starts, onSetUp, onLog }: { starts: string | null; onSetUp: () => void; onLog: () => void }) {
  const month = starts && new Date(`${starts}-15T12:00:00`).toLocaleDateString([], { month: 'long' })
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-3 px-8 pb-6 text-center">
      <PigSide fill={0} tone="accent" className="w-[7.5rem] opacity-80" />
      <p data-mode-enter className="mt-2 font-display text-2xl leading-tight text-(--brand)">
        {month ? `Your piggy banks start in ${month}` : 'No piggy banks yet'}
      </p>
      <p data-mode-enter className="max-w-[18rem] text-[0.8235rem] text-muted-foreground">
        {month ? 'Until then, Piglet keeps an eye on your spending.'
          : 'Piggy banks are your monthly budget. Piglet can suggest some from what you usually spend.'}
      </p>
      {!month && <Button variant="approve" className="mt-2 h-10 px-5" onClick={onSetUp}>Set up piggy banks</Button>}
      <button onClick={onLog} className="mt-1 rounded-md px-2 py-1 text-[0.7647rem] text-muted-foreground underline-offset-4 hover:underline">
        See what Piglet’s been up to
      </button>
    </div>
  )
}

function QuietRow({ icon: Icon, label, detail, onClick, tone }: { icon: typeof Repeat; label: string; detail?: string; onClick: () => void; tone?: 'accent' }) {
  return (
    <button onClick={onClick} className="flex h-11 items-center gap-2.5 pl-2.5 pr-3 text-left transition-colors hover:bg-(--bg-inset)/60 active:bg-(--bg-inset)">
      <span className="flex size-6 shrink-0 items-center justify-center rounded-lg bg-(--accent-subtle) text-(--accent)"><Icon className="size-3.5" /></span>
      <span className="min-w-0 flex-1 truncate text-foreground">{label}</span>
      {detail && <span className={cn('shrink-0 tabular-nums', tone === 'accent' ? 'text-(--accent)' : 'text-muted-foreground')}>{detail}</span>}
      <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" />
    </button>
  )
}

const subscriptionsDetail = (recurring: Recurring | null) => {
  const total = recurring ? monthlyTotal([...recurring.subscriptions, ...recurring.bills], recurring.currency) : null
  return total ? `${fmtMoney(total, recurring!.currency, { whole: true })}/mo` : undefined
}

export type Tone = 'accent' | 'warning' | 'danger'
export const toneOf = (p: Pick<PiggyBankRow, 'left_minor' | 'available_minor'>): Tone => p.left_minor < 0 ? 'danger' : fillOf(p) < 0.2 ? 'warning' : 'accent'
// Over is empty, not full: a solid red pig read as a full one. (Its amount says how far over.)
export const fillOf = (p: Pick<PiggyBankRow, 'left_minor' | 'available_minor'>) =>
  p.left_minor < 0 ? 0 : p.available_minor > 0 ? Math.max(0, Math.min(1, p.left_minor / p.available_minor)) : 0

// A wavy surface for the animated fill: one wave period per 25 units, 200 wide so it still
// covers the pig (100 wide) while it slides left by 50 and loops.
const WAVE = `M0 0 ${Array.from({ length: 16 }, (_, i) => `q6.25 ${i % 2 ? 2.4 : -2.4} 12.5 0`).join(' ')} V80 H0 Z`

const COIN_GAP = 0.32  // seconds between coins dropping into the slot

// The pig in profile, facing right. ``animated`` (the detail sheet) fills it up from empty with a
// sloshing surface, drops a coin in the slot and bobs; the log row draws it still.
export function PigSide({ fill, tone, heat = false, color: override, coin = false, animated = false, coins = 1, slow = false, className, pigId }: {
  fill: number; tone: Tone; animated?: boolean; className?: string
  /** a budget pig: its colour follows how full it is (heatColor) instead of the tone's */
  heat?: boolean
  /** a set colour instead (a goal's own: goalColor) */
  color?: string
  /** a coin over the slot, about to drop in: a savings goal (money going in, never draining) */
  coin?: boolean
  /** which piggy bank this draws, for the home ↔ log flight (lib/fly.ts) */
  pigId?: string
  /** animated: how many coins drop into the slot, one after another */
  coins?: number
  /** animated: fill over the time the coins take to drop (the recap's refill), not 1.6 s */
  slow?: boolean
}) {
  const id = `pig-${useId().replace(/:/g, '')}`
  const [shown, setShown] = useState(animated ? 0 : fill)
  useEffect(() => {
    if (!animated) { setShown(fill); return }
    const t = setTimeout(() => setShown(fill), 450) // once the sheet has slid up
    return () => clearTimeout(t)
  }, [fill, animated])
  const top = 64 - 57 * shown // ear tip to feet: y 7 → 64
  const color = heat || override ? undefined : tone === 'danger' ? 'text-(--danger)' : tone === 'warning' ? 'text-(--warning)' : 'text-(--accent)'
  return (
    <svg viewBox={animated ? '0 -22 100 90' : coin ? '0 -4 100 72' : '0 0 100 68'} className={cn('h-auto transition-colors duration-500 motion-reduce:transition-none', color, animated && 'pig-bob', className)}
      // A budget pig that's over is empty and grayed out; its amount, in red, says how far over.
      style={override ? { color: override } : heat ? { color: tone === 'danger' ? 'var(--text-muted)' : heatColor(fill, false) } : undefined} aria-hidden="true" data-pig-id={pigId}>
      <defs>
        <clipPath id={id}>
          <ellipse cx="46" cy="36" rx="33" ry="22" />
          <rect x="72" y="27" width="18" height="17" rx="6" />
          <path d="M58 20 C57 12 61 7 68 7 C70 13 69 19 64 24 Z" />
          <rect x="24" y="48" width="9" height="16" rx="3.5" />
          <rect x="36" y="50" width="9" height="14" rx="3.5" />
          <rect x="54" y="50" width="9" height="14" rx="3.5" />
          <rect x="65" y="48" width="9" height="16" rx="3.5" />
        </clipPath>
        <clipPath id={`${id}-slot`}><rect x="0" y="-30" width="100" height="47" /></clipPath>
      </defs>
      <path className={animated ? 'pig-tail' : undefined} d="M14 33 c-6 0 -9 -5 -6 -8 c3 -3 7 1 3 4 c-2 1.5 -5 1 -7 -1"
        fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" opacity={0.55} />
      <g clipPath={`url(#${id})`}>
        <rect y="0" width="100" height="68" fill="currentColor" opacity={0.18} />
        {animated ? (
          <g style={{ transform: `translateY(${shown > 0 ? top : 70}px)`,
            transition: `transform ${slow ? 0.5 + coins * COIN_GAP : 1.6}s cubic-bezier(.3,.7,.2,1)` }}>
            <path className="pig-wave" d={WAVE} fill="currentColor" />
          </g>
        ) : (
          // The level moves (Week ↔ Month, new spending) rather than jumping; drawn full height and
          // shifted down so it can slide.
          <rect x="0" y="0" width="100" height="68" fill="currentColor" className="pig-level"
            style={{ transform: `translateY(${top}px)` }} />
        )}
      </g>
      {/* An inner ear line so the ear reads against the body. */}
      <path d="M61 19 C61 14 63 11 66 10.5" fill="none" stroke="var(--background)" strokeWidth="1.4" strokeLinecap="round" opacity={0.5} />
      <rect x="38" y="15.5" width="15" height="3.4" rx="1.7" fill="var(--background)" />
      <circle cx="68" cy="29" r="2.3" fill="var(--background)" />
      <ellipse cx="85" cy="35.5" rx="1.6" ry="2.6" fill="var(--background)" />
      {coin && !animated && (
        <g aria-hidden>
          {/* just above the slot (y 15.5), about to drop in */}
          <circle cx="45.5" cy="6.5" r="7" fill="currentColor" stroke="var(--background)" strokeWidth="1.2" />
          <circle cx="45.5" cy="6.5" r="5.2" fill="none" stroke="var(--background)" strokeWidth="0.8" opacity={0.45} />
          <text x="45.5" y="6.9" textAnchor="middle" dominantBaseline="middle" fill="var(--background)"
            style={{ fontSize: 8, fontWeight: 700 }}>$</text>
        </g>
      )}
      {animated && tone !== 'danger' && (
        <g clipPath={`url(#${id}-slot)`}>
          {Array.from({ length: coins }, (_, i) => (
            <g key={i} className="pig-coin" style={i ? { animationDelay: `${0.5 + i * COIN_GAP}s` } : undefined}>
              <circle cx="45.5" cy="-12" r="6" className="fill-(--warning)" />
              <rect x="44.5" y="-15.5" width="2" height="7" rx="1" fill="var(--background)" opacity={0.45} />
            </g>
          ))}
        </g>
      )}
    </svg>
  )
}
