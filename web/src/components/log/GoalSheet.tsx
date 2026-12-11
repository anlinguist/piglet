// One goal, kept simple (goals.py has the detail): the pig filling up as it's saved or paid down,
// how far along it is, one line on whether it's on track, what this week / paycheck / month asks
// for (a card: its plan's month), and the balance over time. Which account
// it's measured in (and a card's statement date) and when that was updated sit quietly at the
// bottom. The sheet keeps one height: the top and the Ask button stay put, the middle scrolls,
// and the chart's room is kept while it loads. Anything more ("what if I paid $500 a month?") is a question for Piglet.
// A goal that sets money aside from a pool has "+ Set aside" and "Take back": a small amount
// field, checked by the server (free money only; never more than it holds). Nothing moves
// between accounts, and the sheet says so.
import { useEffect, useRef, useState } from 'react'
import { Lock, MessageSquareText, Minus, Plus, X } from 'lucide-react'
import { useSheetDrag } from '@/hooks/useSheetDrag'
import { getPiggyBank, setAside, type GoalInfo, type PiggyBankDetail, type PiggyBankRow, type PiggyView } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { Button } from '@/components/ui/button'
import { goalColor, goalCovered, GoalRing, goalLensWord, goalOf, goalSub, PigSide } from './PiggyBanks'

const day = (iso: string, year = true) => new Date(`${iso}T12:00:00`).toLocaleDateString([], { month: 'short', day: 'numeric', ...(year ? { year: 'numeric' } : {}) })

/** One sentence: done, on track, or what it takes to get there by the date. */
function standing(g: GoalInfo): string {
  const whole = (m: number) => fmtMoney(m, g.currency, { whole: true })
  const saving = g.kind === 'save'
  const covered = goalCovered(g)
  if (covered != null) {
    return `Your accounts have less than your goals hold, so ${whole(covered)} of this is covered right now.`
  }
  if (g.reached) {
    return saving ? 'You got there.'
      : g.account_type === 'credit' && g.target_minor === 0 ? 'Paid off. Pay each statement in full to keep it that way.'
      : `Paid down to ${whole(g.target_minor)}.`
  }
  if (g.waiting_for) {
    const until = g.waiting_for.until
      ? `, expected around ${new Date(`${g.waiting_for.until}T12:00:00`).toLocaleDateString([], { month: 'long', year: 'numeric' })}` : ''
    return `Waiting for ${g.waiting_for.name}${until}. Its turn comes after that, in your funding order.`
  }
  if (g.plan) return planLine(g)
  if (!g.target_date) return g.pool ? 'No date set: it grows as you set money aside.'
    : saving ? 'No date set: it grows as you add to it.' : 'No date set: it fills as you pay it down.'
  const by = day(g.target_date)
  if (g.pace?.status === 'behind' && g.needed) {
    return `A little behind. About ${whole(g.needed.per_month_minor)} a month gets you there by ${by}.`
  }
  return `On track to finish by ${by}.`
}

/** A card's plan in one sentence: where its monthly payment leads, after the new charges that
 *  usually go on the card (goals.py estimates it). */
function planLine(g: GoalInfo): string {
  const whole = (m: number) => fmtMoney(m, g.currency, { whole: true })
  const p = g.plan!
  if (!p.amount_minor) return 'No monthly amount set yet. Piglet can suggest one that fits your budget.'
  if (!p.monthly_minor && g.target_date) {
    return `No monthly amount set. Paying it off by ${day(g.target_date)} means bringing it down about `
      + `${whole(p.amount_minor)} a month, after whatever goes on the card.`
  }
  if (!p.payoff) return `Bringing it down ${whole(p.amount_minor)} a month.`
  const when = new Date(`${p.payoff.date}T12:00:00`).toLocaleDateString([], { month: 'long', year: 'numeric' })
  return `Bringing it down ${whole(p.amount_minor)} a month, it’s paid off around ${when} (an estimate).`
}

export function GoalSheet({ pig, view = 'month', onAsk, onClose, onDismissed, onChanged, closing }: {
  pig: PiggyBankRow; pigs?: PiggyBankRow[]; view?: PiggyView; onAsk: () => void
  onClose: () => void; onDismissed: () => void; closing: boolean
  /** money was set aside or taken back: home refreshes */
  onChanged?: () => void
}) {
  const [detail, setDetail] = useState<PiggyBankDetail | null | 'error'>(null)
  const [n, setN] = useState(0)
  const drag = useSheetDrag(onDismissed)
  useEffect(() => {
    getPiggyBank(pig.id, new Date().toISOString().slice(0, 7), view).then(setDetail, () => setDetail('error'))
  }, [pig.id, view, n])
  const row = detail && detail !== 'error' ? detail.piggy_bank : pig
  const g = row.goal!
  const whole = (m: number) => fmtMoney(m, g.currency, { whole: true })
  const saving = g.kind === 'save'
  const lens = g.period && !g.reached ? g.period : null
  return (
    <div className={`modal-overlay ${closing ? 'modal-overlay--exit' : ''}`} onClick={onClose}>
      <div className={`modal ${closing ? 'modal--exit' : ''} ${saving ? 'goal-save' : ''}`} onClick={(e) => e.stopPropagation()} {...drag}
        style={{ height: 'min(85vh, calc(var(--vv-h, 100dvh) - 16px))' }}>
        <div className="sheet-handle" />
        <div className="modal-header">
          <h2 className="modal-title">{row.name}</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}><X className="size-4" /></button>
        </div>
        {/* Pinned: the pig, how far along it is and whether it's on track. */}
        <div className="settings flex shrink-0 flex-col items-center px-4 pb-3 pt-5 text-center">
          {saving
            ? <PigSide fill={g.fill} tone="accent" color={goalColor(g)} animated coins={2} className="w-44" />
            : <GoalRing g={g} size="sheet" className="h-32" />}
          <p className={`mt-2 text-[1.6rem] font-semibold leading-tight tabular-nums ${saving ? 'text-(--gold-ink)' : 'text-foreground'}`}>{goalOf(g)}</p>
          <p className="text-[0.7647rem] tabular-nums text-muted-foreground">{goalSub(g)}</p>
          <p className="mt-1 max-w-xs text-[0.8235rem] text-muted-foreground">{standing(g)}</p>
        </div>
        {/* The one scrolling part. The chart takes whatever height is left (so the fixed-height sheet
            never looks half empty), with a pulsing skeleton in that room while the history loads. */}
        <div className="modal-body settings flex flex-col border-t border-border px-4 pb-4">
          {g.plan && !g.reached && !g.waiting_for ? <ThisMonth g={g} /> : lens && (
            <div className="mt-4 flex items-baseline justify-between rounded-xl border border-border bg-(--bg-surface) px-4 py-3">
              <span className="text-[0.8235rem] text-muted-foreground">{goalLensWord(lens.lens).replace(/^./, (c) => c.toUpperCase())}</span>
              <span className="text-[1.0588rem] font-semibold tabular-nums">
                {lens.left_minor > 0 ? `${g.pool ? 'Set aside' : saving ? 'Add' : 'Pay'} ${whole(lens.left_minor)}` : 'All set'}
              </span>
            </div>
          )}

          {g.cards && <Cards g={g} />}

          <div className="mt-4 flex min-h-[9rem] flex-1 flex-col px-1">
            <History g={g} loading={detail === null}
              points={detail !== 'error' && g.history && g.history.length > 1 ? g.history : null} />
          </div>

          {g.pool && <SetAside goalId={row.id} g={g} onDone={() => { setN((k) => k + 1); onChanged?.() }} />}

          <p className="mt-4 text-center text-[0.7059rem] text-muted-foreground">
            {g.private && <><Lock className="mr-1 inline size-3 align-[-1px]" aria-hidden />Only you see this goal · </>}
            {g.pool ? `Set aside from ${g.account}; nothing moves between accounts` : g.account}
            {g.statement ? ` · statement of ${day(g.statement.date, false)}${g.plan ? ` (${whole(g.statement.balance_minor)}, due ${day(g.statement.due_date, false)})` : ''}` : ''}
            {g.projection.apr_percent != null && g.plan ? ` · ${g.projection.apr_percent}% APR` : ''}
            {g.measure_note ? ' · current balance until a statement comes through' : ''}
            {g.balance_as_of ? ` · updated ${day(g.balance_as_of, false)}` : ''}
          </p>
        </div>
        {/* Always in reach at the very bottom, below the scrolling part. */}
        <div className="settings shrink-0 border-t border-border px-4 pb-[max(12px,env(safe-area-inset-bottom))] pt-3">
          <Button variant="approve" className="h-10 w-full gap-2" onClick={onAsk}>
            <MessageSquareText className="size-4" /> Ask Piglet about {row.name}
          </Button>
        </div>
      </div>
    </div>
  )
}

/** A card plan's statement cycle: how far it's come down against the plan, and why (payments
 *  against new charges and interest), with what's left to pay before the next statement. */
function ThisMonth({ g }: { g: GoalInfo }) {
  const whole = (m: number) => fmtMoney(m, g.currency, { whole: true })
  const p = g.plan!
  const c = p.cycle
  const t = p.to_date
  // With a monthly amount it's judged from where the plan began, so a big month covers a lean one.
  const more = t ? Math.max(0, t.expected_minor - t.down_minor) : Math.max(0, p.amount_minor - c.down_minor)
  const target = t ? t.expected_minor : p.amount_minor
  const rows: [string, string][] = [
    ['Paid', whole(c.paid_minor)],
    ['New charges', whole(c.charges_minor)],
    ...(c.interest_minor ? [['Interest', whole(c.interest_minor)] as [string, string]] : []),
    ...(p.typical_charges_minor != null ? [['In a usual month', `${whole(p.typical_charges_minor)} of new charges`] as [string, string]] : []),
  ]
  return (
    <div className="mt-4 shrink-0 overflow-hidden rounded-xl border border-border bg-(--bg-surface)">
      <div className="flex items-baseline justify-between gap-3 px-4 pt-3">
        <span className="min-w-0 text-[0.8235rem] text-muted-foreground">{c.statement ? `Since the ${day(c.start, false)} statement` : 'This month'}</span>
        <span className="shrink-0 whitespace-nowrap text-[1.0588rem] font-semibold tabular-nums">
          {c.down_minor >= 0 ? `Down ${whole(c.down_minor)}` : `Up ${whole(-c.down_minor)}`}
          {p.amount_minor && !t ? <span className="text-[0.8235rem] font-normal text-muted-foreground"> of {whole(p.amount_minor)}</span> : null}
        </span>
      </div>
      <ul className="px-4 pb-2 pt-1.5 text-[0.7647rem] tabular-nums">
        {rows.map(([k, v]) => (
          <li key={k} className="flex justify-between py-0.5"><span className="text-muted-foreground">{k}</span><span>{v}</span></li>
        ))}
      </ul>
      {p.amount_minor > 0 && (
        <p className="border-t border-border px-4 py-2.5 text-[0.7647rem] leading-snug text-muted-foreground">
          {t && <>Down {whole(Math.max(0, t.down_minor))} since {day(t.since, false)}; the plan expects {whole(t.expected_minor)} by {day(t.by, false)}. </>}
          {more > 0 ? <>Pay <span className="font-semibold text-foreground">{whole(more)}</span> more by {day(t ? t.by : c.next, false)}{t ? '' : ` to be down ${whole(target)}`}, plus whatever else goes on the card.</>
            : <>{t ? 'You’re on plan.' : `On plan for this ${c.statement ? 'statement' : 'month'}.`}</>}
        </p>
      )}
    </div>
  )
}

/** A plan across several cards: each card's balance, rate and next due date, and which one
 *  extra goes to first (the highest rate). */
function Cards({ g }: { g: GoalInfo }) {
  const whole = (m: number) => fmtMoney(m, g.currency, { whole: true })
  const focus = g.plan?.focus?.account_id
  return (
    <ul className="settings-group mt-3 shrink-0 overflow-hidden rounded-xl border border-border bg-(--bg-surface) text-[0.7647rem]">
      {g.cards!.map((c) => (
        <li key={c.account_id} className="flex items-center justify-between gap-3 px-4 py-2.5">
          <span className="min-w-0">
            <span className="block truncate text-[0.8235rem] text-foreground">{c.account}</span>
            <span className="block truncate text-muted-foreground">
              {[c.apr_percent != null && `${c.apr_percent}% APR`, c.statement && `due ${day(c.statement.due_date, false)}`,
                c.account_id === focus && 'extra goes here first'].filter(Boolean).join(' · ')}
            </span>
          </span>
          <span className="shrink-0 tabular-nums">{c.balance_minor != null ? whole(Math.max(0, c.balance_minor)) : '—'}</span>
        </li>
      ))}
    </ul>
  )
}

/** "+ Set aside" and "Take back": each opens one amount field; the server checks it (free money
 *  only, never more than the goal holds) and its message shows here if it says no. */
function SetAside({ goalId, g, onDone }: { goalId: string; g: GoalInfo; onDone: () => void }) {
  const [mode, setMode] = useState<'set' | 'back' | null>(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const input = useRef<HTMLInputElement>(null)
  const pool = g.pool!
  const whole = (m: number) => fmtMoney(m, g.currency, { whole: true })
  const free = Math.max(0, pool.free_minor)
  const minor = toMinor(text)
  const open = (m: 'set' | 'back') => { setMode(m); setText(''); setError(null); setTimeout(() => input.current?.focus(), 0) }
  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!minor || !mode) return
    setBusy(true); setError(null)
    try {
      await setAside(goalId, minor, mode === 'back')
      setMode(null); setText('')
      onDone()
    } catch (err) { setError((err as Error).message) } finally { setBusy(false) }
  }
  if (!mode) {
    return (
      <div className="mt-4 flex gap-2">
        <Button variant="secondary" className="h-10 flex-1 gap-1.5 border border-border" onClick={() => open('back')} disabled={pool.held_minor <= 0}>
          <Minus className="size-4" /> Take back
        </Button>
        <Button variant="secondary" className="h-10 flex-1 gap-1.5 border border-border" onClick={() => open('set')}>
          <Plus className="size-4" /> Set aside
        </Button>
      </div>
    )
  }
  return (
    <form onSubmit={(e) => void submit(e)} className="mt-4 rounded-xl border border-border bg-(--bg-surface) px-4 py-3">
      <label className="flex items-baseline justify-between text-[0.8235rem] text-muted-foreground" htmlFor="set-aside-amount">
        <span>{mode === 'set' ? 'Set aside' : 'Take back'}</span>
        <span className="tabular-nums">{mode === 'set' ? `${whole(free)} free` : `${whole(pool.held_minor)} set aside`}</span>
      </label>
      <div className="mt-2 flex items-center gap-2">
        <span className="text-[1.0588rem] font-semibold text-muted-foreground">$</span>
        <input id="set-aside-amount" ref={input} inputMode="decimal" autoComplete="off" placeholder="0"
          value={text} onChange={(e) => setText(e.target.value)}
          className="min-w-0 flex-1 bg-transparent text-[1.4rem] font-semibold tabular-nums outline-none placeholder:text-muted-foreground/50" />
      </div>
      {error && <p className="mt-1 text-xs text-(--danger)">{error.replace(/^./, (c) => c.toUpperCase())}.</p>}
      <div className="mt-3 flex gap-2">
        <Button type="button" variant="secondary" className="h-9 flex-1 border border-border" onClick={() => setMode(null)} disabled={busy}>Cancel</Button>
        <Button type="submit" variant="approve" className="h-9 flex-1" disabled={busy || !minor}>
          {mode === 'set' ? 'Set aside' : 'Take back'}
        </Button>
      </div>
      <p className="mt-2 text-center text-[0.7059rem] text-muted-foreground">
        {mode === 'set' ? 'It stays in your accounts, earmarked for this goal.' : 'It goes back to free money in your accounts.'}
      </p>
    </form>
  )
}

/** "1,200.50" or "$40" → minor units; null when it isn't a positive amount. */
function toMinor(text: string): number | null {
  const t = text.replace(/[$,\s]/g, '')
  if (!/^\d+(\.\d{0,2})?$/.test(t)) return null
  const [whole, cents = ''] = t.split('.')
  const minor = Number(whole) * 100 + Number((cents + '00').slice(0, 2))
  return minor > 0 && Number.isSafeInteger(minor) ? minor : null
}

/** The goal over time: for saving, what it has put away (so it matches "$1,575 of $3,000", not the
 *  whole account); for paying down, what's still owed (a card: everything owed on it). Drag a finger (or the mouse) along it to
 *  read any day: a line and dot follow, and that day's amount shows above. While scrubbing, the
 *  sheet neither scrolls nor drags (touch-action: none, and its touch events stop here). */
function History({ g, points, loading }: { g: GoalInfo; points: GoalInfo['history'] | null; loading: boolean }) {
  const h = points ?? []
  const [at, setAt] = useState<number | null>(null)
  if (h.length < 2) {
    // Loading: a pulsing chart-shaped skeleton. Nothing to draw yet: a quiet line. Same room either way.
    return (
      <div className="flex min-h-0 flex-1 flex-col" aria-busy={loading || undefined}>
        <p className="mb-1 h-5" />
        <div className="relative min-h-[5rem] flex-1">
          {loading ? (
            <div className="absolute inset-0 animate-pulse overflow-hidden rounded-lg bg-(--accent-subtle) motion-reduce:animate-none" aria-label="Loading history">
              <svg viewBox="0 0 300 64" preserveAspectRatio="none" className="absolute inset-x-0 bottom-0 h-2/3 w-full text-(--accent) opacity-25" aria-hidden>
                <path d="M0 40 C40 34 60 46 100 38 S170 26 210 30 S270 18 300 22 L300 64 L0 64 Z" fill="currentColor" />
              </svg>
            </div>
          ) : (
            // Nothing to draw yet: the empty chart itself (faint guide lines and a baseline), with
            // where it starts underneath, so it reads as a chart waiting for its first days.
            <svg viewBox="0 0 300 64" preserveAspectRatio="none" className="absolute inset-0 h-full w-full text-muted-foreground"
              role="img" aria-label="No history yet">
              {[16, 32, 48].map((y) => (
                <line key={y} x1="0" x2="300" y1={y} y2={y} stroke="currentColor" strokeWidth={1} opacity={0.12}
                  strokeDasharray="3 4" vectorEffect="non-scaling-stroke" />
              ))}
              <line x1="0" x2="300" y1="63.5" y2="63.5" stroke="currentColor" strokeWidth={1} opacity={0.3} vectorEffect="non-scaling-stroke" />
            </svg>
          )}
        </div>
        <div className="mt-1 flex justify-between text-[0.7059rem] tabular-nums text-muted-foreground">
          {loading ? <span>&nbsp;</span> : <>
            <span>{day(g.start_date, false)} · {fmtMoney(g.measured_by === 'set_aside' || g.kind === 'save' ? Math.max(0, g.progress_shown_minor) : g.measured_minor, g.currency, { whole: true })}{g.kind === 'pay_down' ? ' owed' : g.pool ? ' set aside' : ' saved'}</span>
            <span>Today</span>
          </>}
        </div>
      </div>
    )
  }
  const saving = g.kind === 'save'
  const val = (pt: { balance_minor: number; progress_minor: number }) => (saving ? Math.max(0, pt.progress_minor) : pt.balance_minor)
  const vals = h.map(val)
  const lo = Math.min(...vals), hi = Math.max(...vals)
  const W = 300, H = 64
  const x = (i: number) => (h.length > 1 ? (i / (h.length - 1)) * W : W / 2)
  const y = (v: number) => (hi === lo ? H / 2 : H - 4 - ((v - lo) / (hi - lo)) * (H - 8))
  const d = h.map((pt, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(val(pt)).toFixed(1)}`).join(' ')
  const first = h[0]!, last = h[h.length - 1]!
  const what = g.pool ? ' set aside' : saving ? ' saved' : ' owed'
  const money = (m: number) => fmtMoney(m, g.currency, { whole: true })
  const pick = (e: React.PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect()
    const k = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width))
    setAt(Math.round(k * (h.length - 1)))
  }
  const stop = (e: React.TouchEvent) => e.stopPropagation()
  const sel = at != null ? h[at] : null
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <p className="mb-1 h-5 text-center text-[0.8235rem] tabular-nums" aria-live="polite">
        {sel ? <><span className="text-muted-foreground">{day(sel.date)} · </span>{money(val(sel))}{what}</> : null}
      </p>
      <div className="relative min-h-[5rem] flex-1 touch-none select-none" style={{ WebkitUserSelect: 'none' }}
        onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); pick(e) }}
        onPointerMove={(e) => { if (e.buttons || e.pointerType === 'touch' || e.pointerType === 'mouse') pick(e) }}
        onPointerUp={() => setAt(null)} onPointerCancel={() => setAt(null)} onPointerLeave={(e) => { if (e.pointerType === 'mouse') setAt(null) }}
        onTouchStart={stop} onTouchMove={stop} onTouchEnd={stop}>
        <svg viewBox={`0 0 ${W} ${H}`} className="absolute inset-0 h-full w-full text-(--accent)" preserveAspectRatio="none" role="img"
          aria-label={`${g.pool ? 'Set aside' : saving ? 'Saved' : 'Owed'}: ${money(val(first))} on ${day(first.date)}, ${money(val(last))} on ${day(last.date)}`}>
          <path d={`${d} L${W} ${H} L0 ${H} Z`} fill="currentColor" opacity={0.12} />
          <path d={d} fill="none" stroke="currentColor" strokeWidth={2} vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
          {sel && <line x1={x(at!)} x2={x(at!)} y1={0} y2={H} stroke="currentColor" strokeWidth={1} opacity={0.5} vectorEffect="non-scaling-stroke" />}
        </svg>
        {sel && (
          // The dot sits outside the stretched SVG so it stays round.
          <span aria-hidden className="pointer-events-none absolute size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-(--bg-elevated) bg-(--accent)"
            style={{ left: `${(x(at!) / W) * 100}%`, top: `${(y(val(sel)) / H) * 100}%` }} />
        )}
      </div>
      <div className={`mt-1 flex justify-between text-[0.7059rem] tabular-nums text-muted-foreground transition-opacity ${sel ? 'opacity-40' : ''}`}>
        <span>{day(first.date, false)} · {money(val(first))}</span>
        <span>{day(last.date, false)} · {money(val(last))}{what}</span>
      </div>
    </div>
  )
}
