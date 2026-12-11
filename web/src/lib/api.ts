// Same-origin JSON API. The session is an HttpOnly cookie, so nothing auth-related lives in
// JS. Mutating calls always send JSON with our Origin (the server rejects anything else).

import type { LinkHints } from '@/lib/plaid'
import { lock } from '@/lib/lock'

export class AuthError extends Error {}
/** The server wants a recent passkey check (Face ID) before this action. */
export class PasskeyRequired extends Error {
  constructor(message: string, readonly hasPasskey: boolean) { super(message) }
}
/** Not in a demo space (inviting, banks, managing people): 403 {"code": "demo"}. The message is
 *  the server's, written to be shown. */
export class DemoRestricted extends Error {}
/** The person closed the passkey sheet: callers stay quiet. */
export class StepUpCancelled extends Error {
  constructor() { super('Cancelled.') }
}

// The passkey sheet (components/PasskeyPrompt.tsx) registers itself here. sendJSON calls it
// when an action needs step-up, then retries the request once.
type StepUp = (hasPasskey: boolean) => Promise<void>
let stepUp: StepUp | null = null
export const setStepUpHandler = (fn: StepUp | null) => { stepUp = fn }
/** Show an action's error, except when the person backed out of the passkey sheet. */
export const alertError = (e: unknown) => { if (!(e instanceof StepUpCancelled)) window.alert((e as Error).message) }

export type Role = 'owner' | 'member'
export type Member = {
  id: string; display_name: string; email: string; role: Role; picture: string
  /** a demo's pretend partner: can't sign in or see anything */
  stand_in: boolean
}
/** standard: a real space; demo: one person's sample space (made-up data, a pretend partner) */
export type SpaceKind = 'standard' | 'demo'
export type SpaceSummary = { id: string; name: string; role: Role; members: number; kind: SpaceKind }
export type InviteForMe = { id: string; space_name: string; invited_by: string; expires_at: number }
export type User = { id: string; email: string; display_name: string; given_name: string; picture: string }
export type Connection = {
  id: string; institution_name: string; status: 'ok' | 'reauth_required' | 'error'
  status_detail: string | null; last_synced_at: number | null; linked_by: string
  new_accounts_available: boolean; mine: boolean
  /** linked before card and loan details were asked for, with a card or loan: reconnecting adds them */
  card_details_missing: boolean
  /** "Check for new transactions": when, and who asked */
  refreshed_at: number | null; refreshed_by: string | null
}
export type Account = {
  id: string; name: string; mask: string | null; type: string; subtype: string | null; currency: string
  visibility: 'shared' | 'private'; include_in_budget: number; institution_name: string
  connection_status: string; linked_by: string; linked_by_id: string; connection_id: string
  as_of_date: string | null; current_minor: number | null; available_minor: number | null
  limit_minor: number | null; mine: boolean
}
/** GET /api/me: who you are and which spaces you're in (or invited to). */
export type Account0 = {
  user: User
  spaces: SpaceSummary[]
  last_space_id: string | null
  invites: InviteForMe[]
  /** creating a real space (with demos on, the operator's allowlist only) */
  account: { can_create_space: boolean }
  /** the demo: whether it's open to you (the server's demo mode), and yours if you have one */
  demo: { enabled: boolean; space_id: string | null }
  agent: { available: boolean }
  push: { available: boolean; public_key: string | null; subscriptions: number }
  passkeys: { required: boolean; count: number }
  privacy: { version: string; accepted: boolean; url: string }
}
/** GET /api/spaces/{id}: one space as you see it. */
export type SpaceView = {
  space: {
    id: string; name: string; kind: SpaceKind; currency: string; timezone: string; role: Role; large_txn_minor: number
    /** when you joined, if by invite (null if you made the space, and in a demo): older log entries fold into "Earlier" */
    joined_at: number | null
  }
  members: Member[]
  pending_invites: { id: string; email: string; expires_at: number }[]  // owners only
  connections: Connection[]
  accounts: Account[]
  hidden_accounts: { id: string; name: string; mask: string | null; type: string }[]
  /** your "Getting started" card here (server-computed); null in a demo */
  getting_started: GettingStarted | null
}
export type GettingStartedStep = 'bank' | 'piggy_banks' | 'invited' | 'notifications'
/** only the steps that apply to you are present (piggy banks if the space had none when you joined; invite for owners) */
export type GettingStarted = { steps: Partial<Record<GettingStartedStep, boolean>>; done: boolean; dismissed: boolean }
/** What the app screens work from: you, plus the space that's open. */
export type Me = Account0 & SpaceView

export type Thread = {
  id: string; shared: boolean; title: string; createdBy: string; archived: boolean
  seedLogEntryId: string | null; createdAt: number; updatedAt: number; activeTurnId: string | null
  /** proposals in it waiting for a decision (anyone who can read it can decide); Home counts them */
  pendingProposals?: number
}
export type Part =
  | { type: 'text'; text: string }
  | { type: 'tool_call'; toolCallId: string; toolName: string; params: Record<string, unknown>; result?: unknown; error?: string }
  | { type: 'proposal'; proposalId: string; summary: string; status: ProposalStatus; decidedBy?: string | null; result?: string | null; details?: ProposalDetails
      /** only this person can decide it (a change to how they view the piggy banks); others just see it */
      forUserId?: string | null }
  | { type: 'display'; toolCallId: string; card: DisplayCard }
/** A table or chart the server built from a show_* tool: every value and the title come from the database. */
export type DisplayCard =
  | { type: 'transactions'; title: string; more: boolean; rows: {
      id: string; date: string; pending: boolean; amountMinor: number; currency: string
      merchant: string | null; category: string | null; account: string }[] }
  | { type: 'spending'; title: string; groupBy: 'category' | 'merchant' | 'account' | 'member' | 'month'; rows: {
      label: string | null; spentMinor: number; currency: string; transactions: number }[] }
  | { type: 'recurring'; title: string; currency: string; monthlyMinor: number; rows: {
      id: string; merchant: string; cadence: 'weekly' | 'biweekly' | 'monthly' | 'yearly'; amountMinor: number
      previousMinor: number | null; variable: boolean; currency: string; next: string | null; stale: boolean; account: string; paidBack?: boolean }[] }
  /** A memory Piglet saved during the reply (remember): the text is the saved row's. */
  | { type: 'memory'; id: string; text: string; shared: boolean }
export type ProposalStatus = 'pending' | 'accepted' | 'declined' | 'failed'
/** A file attached to a message (attachments.py): kind and mime come from the bytes, the name is cleaned. */
export type Attachment = {
  id: string; name: string; kind: 'image' | 'pdf' | 'text'; mime: string; size: number
  width: number | null; height: number | null; pages: number | null
  /** a PDF's first page as a PNG (?thumb=1) */
  thumb: boolean
}
export type Message = {
  id: string; threadId: string; authorKind: 'user' | 'piglet' | 'system'; authorUserId: string | null
  text: string; parts: Part[]; inReplyTo: string | null; createdAt: number
  attachments: Attachment[]
}
export type LogEntry = {
  id: string; shared: boolean; kind: 'summary' | 'alert' | 'piglet_note' | 'thread_card'
  label: string | null; authorKind: 'piglet' | 'system'; text: string; parts: Part[] | null
  payload: Record<string, unknown> | null; threadId: string | null; createdAt: number
}
export type ReplyDecision = { reply: boolean; reason: string; turnId: string | null }
export type PiggyBankRow = {
  id: string; name: string
  /** shared: the category also feeds another piggy bank, so its purchases get sorted between them */
  categories: { id: string; name: string; shared: boolean }[]
  monthly_minor: number; moved_minor: number; carried_minor: number; available_minor: number
  spent_minor: number; left_minor: number; leftover: 'reset' | 'rollover' | 'put_toward'; leftover_to: string | null
  /** put_toward one of the space's pool goals: set aside for it at the month's end */
  leftover_goal_id?: string | null
  /** how you're viewing it, when that's a week or a pay period (piggy_views.apply); null: by month */
  view?: PiggyLensRow | null
  /** spend: a monthly budget; save / pay_down: a goal measured from an account's balance (goal) */
  kind?: 'spend' | 'save' | 'pay_down'
  goal?: GoalInfo
}
/** A pool: the accounts goals set money aside from (goals.Pool). shared: the space's shared checking
 *  and savings; mine: your own private ones (only ever sent to you). */
export type GoalPool = {
  key: 'shared' | 'mine'; currency: string; balance_minor: number; set_aside_minor: number
  /** negative when the goals hold more than the accounts have */
  free_minor: number; short_minor: number; goals: number; balance_as_of: string | null; accounts: string[]
}
/** A goal as the server worked it out (goals.evaluate): every number comes from the database. */
export type GoalInfo = {
  kind: 'save' | 'pay_down'; currency: string
  /** null for a goal that sets money aside from a pool (pool) */
  account_id: string | null; account: string; account_type: string | null
  /** only you see it (a goal on your private account) */
  private: boolean
  target_minor: number; target_date: string | null; start_date: string; start_balance_minor: number; count_existing: boolean
  /** the account's current balance (a card's includes this cycle's purchases) */
  balance_minor: number; balance_as_of: string | null; synced_at: number | null
  /** what progress is measured from: what a pool goal holds, else the account's balance */
  measured_by: 'set_aside' | 'balance'; measured_minor: number
  /** a card's latest statement (in_grace: the one before was paid in full and this isn't due yet;
   *  carried: what's left of it after the payments since) */
  statement: { date: string; balance_minor: number; due_date: string; paid_since_minor: number; in_grace: boolean
               carried_minor: number | null } | null
  /** a card's payoff plan: the monthly payment, this month's payments and charges, and where it leads */
  plan: GoalPlan | null
  /** a plan covering several cards: each one (statement: its latest) */
  cards: { account_id: string; account: string; balance_minor: number | null; apr_percent: number | null
           minimum_payment_minor: number | null
           statement: { date: string; balance_minor: number; due_date: string; carried_minor: number | null } | null }[] | null
  /** its place in the funding order, and the earlier goal it waits for (until: when that's expected) */
  funding_order: number | null
  waiting_for: { id: string; name: string; until: string | null } | null
  /** a card measured by its balance because no recent statement has come through */
  measure_note: string | null
  /** a pool goal: its pool, what it holds and what that's backed by (less than held when the pool is short) */
  pool: (GoalPool & { held_minor: number; covered_minor: number }) | null
  /** saved (save) or paid down (pay_down) so far; negative when it went the other way */
  progress_minor: number; total_minor: number; remaining_minor: number; reached: boolean
  progress_shown_minor: number; fill: number
  this_month_minor: number; note: string | null
  pace: { expected_minor: number; status: 'ahead' | 'on_pace' | 'behind' } | null
  needed: { per_month_minor: number; per_week_minor: number; per_paycheck_minor?: number } | null
  /** this week / paycheck / month: its share of what's remaining, what's gone in since, what's left of it */
  period: { lens: 'week' | 'pay_period' | 'month'; start: string; end: string; days_left: number
            share_minor: number; done_minor: number; left_minor: number } | null
  projection: {
    estimate: true; recent_per_month_minor?: number; recent_days?: number; reach_date?: string | null
    apr_percent?: number | null; minimum_payment_minor?: number | null
    plan_payment_minor?: number; plan_months?: number; interest_at_plan_minor?: number | null
    interest_at_minimum_minor?: number; minimum_months?: number; minimum_never_pays_off?: boolean
  }
  /** balance_minor: what it's measured by that day (measured_by: a card's carried balance) */
  history?: { date: string; balance_minor: number; progress_minor: number }[]
}
export type GoalPlan = {
  /** how far to bring it down a month, net of new charges and interest (0: none set) */
  monthly_minor: number
  /** that, or with a date and none set, what the date takes */
  amount_minor: number
  /** this statement cycle (since the latest statement; without one, the calendar month) */
  cycle: { start: string; next: string; statement: boolean; from_minor: number; paid_minor: number
           charges_minor: number; interest_minor: number; down_minor: number }
  /** with a monthly amount: since the plan began, how far down it is against what the plan expects
   *  by the end of the cycle under way (expected_done: through the cycles already over) */
  to_date: { since: string; down_minor: number; expected_minor: number; expected_done_minor: number
             by: string; cycles: number } | null
  /** several cards: where extra goes first (the highest APR) */
  focus: { account_id: string; account: string; apr_percent: number } | null
  /** new charges in a typical month (null: not enough history yet) */
  typical_charges_minor: number | null
  /** an estimate: what's owed ÷ the amount */
  payoff: { months: number; date: string } | null
  /** since the statement it counts from: paid, charged, interest and how far down it is now */
  since_statement: { date: string; balance_minor: number; paid_minor: number; charges_minor: number
                     interest_minor: number; down_minor: number } | null
}
/** A piggy bank this week or this pay period: its share of what was left when the stretch began
 *  (spread over the month's days left), what it's spent since and what's left of the share. */
export type PiggyLensRow = {
  lens: 'week' | 'pay_period'; start: string; end: string; days_left: number; next_payday: string | null
  share_minor: number; spent_minor: number; left_minor: number
}
/** What you asked for: month (everything by month), week (everything by week) or mine (your saved views). */
export type PiggyView = 'month' | 'week' | 'mine'
export type PiggyBanks = {
  month: string; currency: string; piggy_banks: PiggyBankRow[]; starts: string | null
  unassigned_minor: number; unassigned: { category_id: string; category: string; spent_minor: number }[]
  /** purchases in shared categories nobody has sorted yet (they count toward no piggy bank) */
  to_sort: { count: number; minor: number }
  /** the pools with goals you can see (the space's, and your own), for the shortfall line */
  pools?: GoalPool[]
  /** income against the plan: the space's, the same for everyone (null: no piggy banks yet) */
  income?: IncomePlan | null
  /** saved: you have views of your own (the switch offers "Mine"); lens: the one lens, or mixed */
  view?: { requested: PiggyView; saved: boolean; lens: 'month' | 'week' | 'pay_period' | 'mixed'; today: string
           needs_pay_schedule: boolean; start?: string; end?: string; days_left?: number; next_payday?: string | null }
}
export type IncomePlan = {
  currency: string
  /** a usual month (the average of the months before), or this month so far without that history */
  usual_income_minor: number; income_is_usual: boolean; usual_months: number; income_this_month_minor: number
  piggy_banks_minor: number
  /** a usual month of spending no piggy bank counts (bills left out of the budget) */
  outside_minor: number; goals_minor: number; goals: { id: string; name: string; monthly_minor: number }[]
  /** income − piggy banks − goals: negative is over */
  left_minor: number
  /** the space's first budget month (begun partway through: it won't line up yet) */
  first_month: boolean
}
/** expected: from what someone told Piglet (expected.py), not history */
export type ForecastEvent = { date: string; kind: 'income' | 'bill' | 'card' | 'expected'; label: string; amount_minor: number
  expected?: boolean
  /** a payoff plan's payment, placed as checking can spare it */
  plan?: boolean }
export type Forecast = {
  currency: string; accounts: string[]; start_minor: number; as_of: string; next_payday: string | null
  /** the lowest the balance gets before the next payday (never below 0) */
  safe_to_spend_minor: number; lowest: { date: string; balance_minor: number }
  short: { date: string; minor: number } | null
  everyday_per_day_minor: number; horizon_days: number
  /** each card with a payoff plan: what the plan needs by the end of its cycle, and what doesn't fit */
  card_plans?: { card: string; goal: string; need_minor: number; by: string; unmet_minor: number }[]
  events: ForecastEvent[]; days: { date: string; balance_minor: number }[]
}
export const getForecast = () => getJSON<{ forecast: Forecast | null }>(`${spacePath()}/forecast`)
export type SortOption = { id: string; name: string }
export type ToSort = {
  id: string; date: string; pending: boolean; amount_minor: number; currency: string; merchant: string
  category: string | null; account: string; mask: string | null; options: SortOption[]; suggested: string | null
}
/** A server-built view of a piggy bank proposal (piggy_banks.card_*), drawn instead of the summary. */
export type ProposalDetails =
  | { kind: 'piggy_banks'; month: string; currency: string; in_order?: boolean; items: {
      name: string; new: boolean; amount_minor: number; was_minor: number | null; categories: string[]
      leftover: 'reset' | 'rollover' | 'put_toward'; leftover_to: string | null }[] }
  | { kind: 'piggy_move'; month: string; currency: string; from: string; to: string; amount_minor: number }
  | { kind: 'remove_piggy_bank'; month: string; name: string }
  /** several goal and piggy bank changes as one card (adjustments.card) */
  | { kind: 'adjustments'; currency: string; private: boolean; items: AdjustmentRow[]
      pools: { key: 'shared' | 'mine'; free_after_minor: number; short_after_minor: number }[] }
export type AdjustmentRow =
  | { action: 'set_aside' | 'take_back'; name: string; amount_minor: number }
  | { action: 'move'; name: string; to: string; amount_minor: number }
  | { action: 'target'; name: string; amount_minor: number; was_minor: number; target_date: string | null; was_date: string | null }
  | { action: 'monthly_amount'; name: string; amount_minor: number; was_minor: number; month: string }
export type PiggyBankDetail = {
  month: string; currency: string; piggy_bank: PiggyBankRow; view?: PiggyBanks['view']
  purchases: { id: string; date: string; budget_date: string | null; pending: number; amount_minor: number; merchant: string; category_id: string | null; category: string | null
               account: string; mask: string | null; budget_excluded: number
               /** someone put it in this piggy bank by hand (rather than its category deciding) */
               sorted: number
               /** split across piggy banks: amount_minor is this one's part, total_minor the purchase */
               split?: boolean; total_minor?: number
               parts?: { piggy_bank_id: string; name: string; amount_minor: number }[] }[]
  moves: { amount_minor: number; other: string; by: string; created_at: number }[]
  /** a goal's sheet: your pay schedule, described ("every other Friday from Oct 9") */
  pay_schedule?: string | null
}
export type Memory = { id: string; text: string; shared: boolean; createdAt: number }

// Every space-owned route lives under /api/spaces/{id}; the app sets the open space here.
let currentSpace = ''
export const setSpace = (id: string) => { currentSpace = id }
export const spacePath = (id = currentSpace) => `/api/spaces/${encodeURIComponent(id)}`

async function request(path: string, init?: RequestInit, retried = false): Promise<Response> {
  let r: Response
  try {
    r = await fetch(`/app${path}`, { credentials: 'same-origin', ...init })
  } catch {
    throw new Error("Couldn't reach Piglet. Check your connection.")
  }
  if (r.status === 401) throw new AuthError('not signed in')
  if (!r.ok) {
    let msg = `HTTP ${r.status}`
    let body: { error?: string; code?: string; hasPasskey?: boolean } = {}
    try { body = await r.json(); msg = body.error ?? msg } catch { /* not JSON */ }
    if (body.code === 'passkey_required') throw new PasskeyRequired(msg, !!body.hasPasskey)
    if (body.code === 'demo') throw new DemoRestricted(msg)
    // The app lock: wait for the lock screen, then try once more.
    if (body.code === 'locked' && !retried) {
      await lock(!!body.hasPasskey)
      return request(path, init, true)
    }
    throw new Error(msg)
  }
  return r
}

export async function getJSON<T>(path: string): Promise<T> {
  return (await request(path)).json() as Promise<T>
}

export async function sendJSON<T>(method: string, path: string, body: unknown = {},
  opts: { stepUp?: boolean } = {}): Promise<T> {
  const send = async () => (await request(path, {
    method, headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  })).json() as Promise<T>
  try {
    return await send()
  } catch (e) {
    if (!(e instanceof PasskeyRequired) || opts.stepUp === false || !stepUp) throw e
    await stepUp(e.hasPasskey) // throws StepUpCancelled if they back out
    return send()
  }
}

export const getAccount = () => getJSON<Account0>('/api/me')
export const keepAlive = () => sendJSON('POST', '/api/session/keepalive', {}, { stepUp: false })
/** Lock this session (the app was just opened), so the next request asks for Face ID. */
export const relock = () => sendJSON('POST', '/api/session/lock', {}, { stepUp: false })

// Passkeys (passkeys.py). These never trigger the step-up sheet themselves.
export type Passkey = { id: string; name: string; synced: boolean; createdAt: number; lastUsedAt: number | null }
export const getPasskeys = () => getJSON<{ required: boolean; steppedUp: boolean; passkeys: Passkey[] }>('/api/passkeys')
export const passkeyOptions = (kind: 'register' | 'auth') =>
  sendJSON<{ options: Record<string, unknown> }>('POST', `/api/passkeys/${kind}/options`, {}, { stepUp: false })
export const finishPasskey = (kind: 'register' | 'auth', credential: unknown, name?: string) =>
  sendJSON<{ ok?: boolean }>('POST', `/api/passkeys/${kind}`, { credential, name }, { stepUp: false })
export const removePasskey = (id: string) => sendJSON('DELETE', `/api/passkeys/${encodeURIComponent(id)}`)
export const getSpace = (id: string) => getJSON<SpaceView>(spacePath(id))
export const createSpace = (name: string) => sendJSON<{ space_id: string }>('POST', '/api/spaces', {
  name, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
})
/** Your demo space: the one you have, else a new one with sample data. */
export const openDemo = () => sendJSON<{ space_id: string; created: boolean }>('POST', '/api/demo', {
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
})
/** Start the demo over: a fresh one, with a new id to switch to. */
export const resetDemo = () => sendJSON<{ space_id: string }>('POST', `${spacePath()}/demo/reset`)
export const dismissGettingStarted = () => sendJSON('POST', `${spacePath()}/getting-started/dismiss`)
export const acceptInvite = (id: string) => sendJSON<{ space_id: string }>('POST', `/api/invites/${id}/accept`)
export const declineInvite = (id: string) => sendJSON('POST', `/api/invites/${id}/decline`)
export const renameSpace = (name: string) => sendJSON('PATCH', spacePath(), { name })
export const deleteSpace = () => sendJSON('DELETE', spacePath())
export const setLargeTxnThreshold = (minor: number) => sendJSON('PATCH', spacePath(), { large_txn_minor: minor })
export const removalPreview = (userId: string) =>
  getJSON<{ banks: string[]; private_threads: number }>(`${spacePath()}/members/${userId}/removal`)
export const removeMember = (userId: string) => sendJSON('DELETE', `${spacePath()}/members/${userId}`)
export const setRole = (userId: string, role: Role) => sendJSON('PATCH', `${spacePath()}/members/${userId}`, { role })
export const refreshConnection = (id: string) => sendJSON<{ refreshed_at: number | null; asked: boolean }>('POST', `${spacePath()}/connections/${id}/refresh`, {})
export const revokeInvite = (id: string) => sendJSON('DELETE', `${spacePath()}/invites/${id}`)
/** Sign out, and stop this device's notifications: the server drops the push subscriptions made in
 * this session plus the endpoint sent here (one from before they were tied to a session), and the
 * browser forgets the subscription. Best effort: signing out never waits on push. */
export async function signOut(): Promise<unknown> {
  let sub: PushSubscription | null = null
  try {
    const reg = 'serviceWorker' in navigator ? await navigator.serviceWorker.getRegistration('/app/') : undefined
    sub = (await reg?.pushManager?.getSubscription()) ?? null
  } catch { /* no push here */ }
  try {
    return await sendJSON('POST', '/auth/logout', sub ? { push_endpoint: sub.endpoint } : {})
  } finally {
    await sub?.unsubscribe().catch(() => {})
  }
}

// Privacy (privacy.py): the policy, consent to it, and deleting your account.
export const PRIVACY_URL = '/app/privacy'
export const TERMS_URL = '/app/terms'
export const acceptPrivacy = (version: string) =>
  sendJSON<{ accepted: boolean }>('POST', '/api/privacy/consent', { version })
export type DeletionStep = { id: string; name: string; action: 'delete' | 'leave' | 'blocked'; banks: string[] }
export const accountDeletionPlan = () => getJSON<{ spaces: DeletionStep[] }>('/api/account/deletion')
export const deleteAccount = () => sendJSON('DELETE', '/api/account')

/** A page of the log, newest first. more: older entries exist (pass the oldest id as before);
 *  earlier: some you can see predate your joining by invite (space.joined_at). */
export type LogPage = { entries: LogEntry[]; more: boolean; earlier: boolean }
export const getLog = (before?: string) =>
  getJSON<LogPage>(`${spacePath()}/log${before ? `?before=${encodeURIComponent(before)}` : ''}`)
export const listThreads = () => getJSON<{ threads: Thread[] }>(`${spacePath()}/threads`)
export const createThread = (body: { shared: boolean; text?: string; title?: string; seedLogEntryId?: string; attachments?: string[] }) =>
  sendJSON<{ thread: Thread; message: Message | null; reply: ReplyDecision | null }>('POST', `${spacePath()}/threads`, body)
export const deleteThread = (id: string) => sendJSON('DELETE', `${spacePath()}/threads/${id}`)
export const updateThread = (id: string, patch: { title?: string; archived?: boolean }) =>
  sendJSON<{ thread: Thread }>('PATCH', `${spacePath()}/threads/${id}`, patch)
export const getMessages = (id: string, before?: string) =>
  getJSON<{ thread: Thread; messages: Message[] }>(
    `${spacePath()}/threads/${id}/messages${before ? `?before=${encodeURIComponent(before)}` : ''}`)
/** How a conversation opened (its first messages), for the long-press peek. */
export const getFirstMessages = (id: string, limit = 4) =>
  getJSON<{ thread: Thread; messages: Message[] }>(`${spacePath()}/threads/${id}/messages?from=start&limit=${limit}`)
export const postMessage = (id: string, text: string, jumpIn = false, attachments: string[] = []) =>
  sendJSON<{ message: Message; reply: ReplyDecision }>('POST', `${spacePath()}/threads/${id}/messages`, { text, jumpIn, attachments })

// Attachments: an upload is the raw file (as application/octet-stream, which a page elsewhere can't
// send), and only its uploader can open it until it's sent with a message.
export async function uploadAttachment(body: Blob, name: string): Promise<Attachment> {
  return (await request(`${spacePath()}/attachments?name=${encodeURIComponent(name)}`, {
    method: 'POST', headers: { 'content-type': 'application/octet-stream' }, body,
  })).json() as Promise<Attachment>
}
/** Take back an upload before sending it (best effort: unsent ones are deleted within the hour anyway). */
export const deleteAttachment = (id: string) => sendJSON('DELETE', `${spacePath()}/attachments/${id}`, {}, { stepUp: false })
export const attachmentUrl = (id: string, thumb = false) => `/app${spacePath()}/attachments/${id}${thumb ? '?thumb=1' : ''}`
export const jumpIn = (id: string) => sendJSON<{ reply: ReplyDecision }>('POST', `${spacePath()}/threads/${id}/jump-in`)
export const cancelTurn = (turnId: string) => sendJSON('POST', `${spacePath()}/turns/${turnId}/cancel`)
/** A proposal this person can decide, for home's attention sheet (conversation.attention_proposals):
 *  its conversation, and the card part exactly as that conversation's messages carry it. */
export type AttentionProposal = {
  threadId: string; threadTitle: string; shared: boolean; createdAt: number
  proposal: Extract<Part, { type: 'proposal' }>
}
export const getAttention = () => getJSON<{ proposals: AttentionProposal[] }>(`${spacePath()}/attention`)
export const decideProposal = (id: string, accept: boolean) =>
  sendJSON<{ proposal: { id: string; status: ProposalStatus } }>('POST', `${spacePath()}/proposals/${id}/${accept ? 'accept' : 'decline'}`)
export const getPiggyBanks = (month?: string, view: PiggyView = 'month') =>
  getJSON<PiggyBanks>(`${spacePath()}/piggy-banks?view=${view}${month ? `&month=${month}` : ''}`)
/** Your own order of the piggy banks on home (piggy_views.save_order); nobody else's changes. */
export const savePigOrder = (ids: string[]) => sendJSON<{ ok: boolean; ids: string[] }>('PUT', `${spacePath()}/piggy-banks/order`, { ids })
export const getPiggyBank = (id: string, month: string, view: PiggyView = 'month') =>
  getJSON<PiggyBankDetail>(`${spacePath()}/piggy-banks/${id}?month=${month}&view=${view}`)
/** Set money aside for a pool goal, or take some back, yourself (goals.set_aside). */
export const setAside = (id: string, amountMinor: number, takeBack = false) =>
  sendJSON<{ ok: boolean; pool: GoalPool; goal: GoalInfo }>('POST', `${spacePath()}/piggy-banks/${id}/set-aside`,
    { amount_minor: amountMinor, take_back: takeBack })
/** piggy_banks: the ones it feeds (several when it's shared between them) */
export type Category = { id: string; name: string; group: string; piggy_banks: SortOption[] }
export const getCategories = () => getJSON<{ categories: Category[] }>(`${spacePath()}/categories`)
/** How a month ended (piggy_banks.recap): per piggy bank, where leftovers go, and next month's refill. */
export type Recap = {
  month: string; next_month: string; currency: string
  piggy_banks: { id: string; name: string; available_minor: number; spent_minor: number; left_minor: number
    leftover: 'reset' | 'rollover' | 'put_toward'; leftover_to: string | null; outcome: 'under' | 'over' | 'even' }[]
  left_minor: number; over_minor: number; rolled_over_minor: number
  put_toward: { to: string; minor: number }[]
  refill: { id: string; name: string; available_minor: number; carried_minor: number }[]
}
export const getRecap = (month: string) => getJSON<Recap>(`${spacePath()}/piggy-banks/recap?month=${month}`)
/** A detected subscription or bill (recurring.py), in your view. */
export type RecurringRow = {
  id: string; merchant: string; cadence: 'weekly' | 'biweekly' | 'monthly' | 'yearly'; amount_minor: number
  currency: string; variable: boolean; next: string | null; last: string | null; stale: boolean; paid_back: boolean
  category: string | null; monthly_minor: number; account: string
}
export type RecurringChoice = 'cancelled' | 'not_recurring' | 'paid_back' | 'not_paid_back' | 'undo'
export const getRecurring = () => getJSON<{ currency: string; subscriptions: RecurringRow[]; bills: RecurringRow[] }>(`${spacePath()}/recurring`)
export const setRecurringChoice = (id: string, choice: RecurringChoice) =>
  sendJSON('PATCH', `${spacePath()}/recurring/${id}`, { choice })
export const getToSort = (month?: string) => getJSON<{ purchases: ToSort[] }>(`${spacePath()}/piggy-banks/to-sort${month ? `?month=${month}` : ''}`)
export type SplitPart = { piggy_bank_id: string; amount_minor: number }
export const updateTransaction = (id: string, body: { category_id?: string; budget_excluded?: boolean; piggy_bank_id?: string
                                                      splits?: SplitPart[] }) =>
  sendJSON('PATCH', `${spacePath()}/transactions/${id}`, body)
export const getMemories = () => getJSON<{ memories: Memory[] }>(`${spacePath()}/memories`)
export const forgetMemory = (id: string) => sendJSON('DELETE', `${spacePath()}/memories/${id}`)

// Banks and accounts
/** banks: checking, savings and cards (with card and loan terms); investments: brokerage and retirement */
export type LinkKind = 'banks' | 'investments'
export const linkToken = (kind: LinkKind = 'banks') =>
  sendJSON<{ link_token: string }>('POST', `${spacePath()}/plaid/link-token`, { kind })
export const exchangeToken = (public_token: string, hints: LinkHints, kind: LinkKind = 'banks') =>
  sendJSON<{ connection_id: string }>('POST', `${spacePath()}/plaid/exchange`, { public_token, kind, ...hints })
export const reconnectToken = (connectionId: string) =>
  sendJSON<{ link_token: string }>('POST', `${spacePath()}/connections/${connectionId}/reconnect`)
export const reconnected = (connectionId: string) => sendJSON('POST', `${spacePath()}/connections/${connectionId}/reconnected`)
export const disconnect = (connectionId: string) => sendJSON('DELETE', `${spacePath()}/connections/${connectionId}`)
export const patchAccount = (id: string, patch: { visibility?: 'shared' | 'private'; include_in_budget?: boolean; hidden?: boolean }) =>
  sendJSON('PATCH', `${spacePath()}/accounts/${id}`, patch)
export const invite = (email: string) => sendJSON<{ invite_id: string; emailed: boolean }>('POST', `${spacePath()}/invites`, { email })
