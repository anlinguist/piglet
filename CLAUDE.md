# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Piglet is a shared-finances agent over Plaid. People are in one or more **spaces** (a couple,
a family, roommates, a business, or one person); each space has its own banks, budgets and conversations. The stack: Python 3.12, uv,
`httpx2`, JSON logging, Secret Manager, and a single GCP VM. The design and
decisions are in `docs/plans/data-model.md`. That document is the source of truth, and the
milestone list at its end shows what exists.

## Commands

```bash
uv sync
uv run pytest                                   # all tests (Plaid is mocked; FakeProvider for sync)
uv run pytest tests/test_visibility.py          # one file
uv run pip-audit
uv run piglet-admin --help                      # operator CLI; README has a sandbox walkthrough
cd web && bun install && bun run build          # frontend -> src/piglet/web_dist (gitignored), served at /app/
cd web && bun run typecheck
scripts/dev-piglet.sh local                     # Vite on :5173 + server on :8002 as DEV_NO_AUTH_EMAIL (data/dev)
scripts/dev-piglet.sh phone                     # named Cloudflare tunnel + real Google sign-in + webhooks
PIGLET_FAKE_PLAID=1 uv run piglet-admin ...     # no Plaid keys needed (refused with PLAID_ENV=production)
./deploy.sh                                     # build + ship to the VM (infra/config.env); --rollback
```

## Architecture

- **Visibility is the core invariant** (`scope.py`). Visibility follows who can read the
  output, never who asked. An `Audience` (everyone in a space, or one member privately) becomes a
  `Scope` (a frozen set of account ids) via `scope_for`. Every read in `queries.py` and every
  transaction write in `planning.py` filters through `scope.sql()`. Scopes are built from
  server-side state (the thread row, the session user), never from tool arguments, and no
  tool schema may contain a user or visibility field. Piggy banks (the budget) are the
  deliberate exception: they always count only shared, `include_in_budget` accounts, so every
  member sees the same numbers. `tests/test_visibility.py` encodes the rules. Add a case there whenever
  you add a query.
- **Money**: integer minor units, negative = money out. The Plaid adapter flips Plaid's sign
  and parses amounts as `Decimal`. Never use floats for money.
- **Schema** (`migrations/NNNN_*.sql`, applied by `db.migrate`): `STRICT` tables, prefixed
  ULID ids (`ids.py`, monotonic within the process, so ordering by id is creation order),
  unix-second timestamps, 'YYYY-MM-DD' dates, and `space_id` on every space-owned
  row. Add a new migration file and never edit an applied one.
- **Sync** (`sync.py`): the provider call happens outside the DB transaction, and the batch,
  cursor and `sync_runs` row commit together. A transaction's `date` is the day it happened (Plaid's `authorized_date`,
  else its date); the bank's posted date is `posted_date`. Months and piggy banks go by `date`, except a monthly bill paid up to 6 days early in a month already paid (a due date on a weekend), which counts toward the month it's for (`budget_date`, set by `recurring.refresh`; `piggy_banks.ON`). User and agent categories, notes and review
  marks are sticky across provider updates and pending→posted. Transfer pairing requires
  both sides to be in a `transfer`-group category.
- **Providers** (`providers/`): `BankProvider` interface, `PlaidProvider` (a small httpx2
  client, not Plaid's SDK), and `FakeProvider` for tests. `ProviderError` messages are safe to
  show to users; anything else is not. Plaid access tokens exist in plaintext only in memory.
  In the DB they are Fernet-sealed (`crypto.CredentialBox`), and they never appear in logs or
  URLs.
- **Spaces** (`spaces.py`, `purge.py`): a person can be in several; nothing crosses between
  them, and an account never moves to another space. Invites must be accepted in the app; they're also emailed
  through a Resend template (`mailer.py`, best effort, names HTML-escaped).
  Owners invite, remove people, change roles, rename and delete; every space keeps an owner.
  Only the person who linked a connection can change an account's visibility or disconnect
  it. Leaving or being removed deletes that person's banks (Plaid Items removed), private
  threads and private memories in that space; deleting a space deletes everything in it.
  Deleting a bank (`purge.delete_connections`) also deletes the alerts about it and takes its rows
  out of stored display cards and tool results (`_redact_copies`); keep that in step when an alert
  or card starts carrying bank data.
  Changes are written to `audit_events` (`spaces.audit`).
- **Server** (`server.py`): every `/app/api` route goes through `_api`. That
  means a Host check, the user taken from the session only, Origin + JSON on mutations, a body
  cap, and generic 500s. Space-owned routes live under `/app/api/spaces/{space}/…`; membership
  is checked per request, and objects from another space are 404. Handlers are sync and run on a worker thread with their own SQLite
  connection. All syncs go through the single `SyncWorker` thread (`worker.py`), so a
  connection never syncs concurrently. Webhooks (`webhooks.py`) are verified before parsing
  is trusted, and a webhook only ever means "this Item has news". Data is always pulled
  with the access token.
- **Agent** (`agent.py`, `agent_tools.py`): each turn's `Scope` comes from the thread's
  audience, never from who asked. Tools are rebuilt per call from server state. The model
  can't write space data. `propose_*` tools store a proposal with a server-written
  summary, and a member applies it (`proposals.py`), so UI cards must show that summary and
  never model text. Tables and charts work the same way: `show_*` tools return a `display`
  card built from the database (`components/chat/DisplayCard.tsx` only draws it), and `remember`
  (which saves without asking) returns a "Remembered" card from the saved row. A proposal is claimed
  (`status = 'pending'` → decided) inside the transaction that applies it, so it applies once. Its log
  note goes no wider than the thread it was decided in, except changes to shared things everyone sees
  (piggy banks, a shared automation's removal), which go to the space (`proposals._note_audience`). Earlier Piglet messages go back as text only, and turns are append-only.
  Tests use `FakeBackend` (tests/conftest.py). Never call the real API from tests.
- **Conversation** (`conversation.py`, `chat_routes.py`, `chat.py`): every thread, log entry
  and memory has an audience. A thread's audience is fixed at creation, and a thread seeded
  from a log entry can't widen it. Anyone can archive a thread; deleting is for its starter (or its owner, if
  private) and space owners (`purge.delete_thread`); the route checks that first, then stops Piglet's
  running turn (`ChatRunner.stop`, which waits for it), then deletes. Live events (`Hub`, at most
  `MAX_PER_USER` streams per person per space, an abuse bound well above real tabs since EventSource
  reconnects; stalled streams go first) are filtered by audience per subscriber. Whether Piglet replies in a shared thread is decided by `classifier.should_reply`;
  it sees only text and has no tools.
- **Attachments** (`attachments.py`, `pdfthumb.py`, `components/chat/Attachments.tsx`): photos, PDFs
  and UTF-8 text files (CSV…) on people's messages. An upload is its uploader's until `attach` binds
  it to their message (same transaction); then it's visible exactly to the thread's audience
  (`readable`; 404 otherwise). Types come from the bytes, never the name; PDFs open only in the
  rlimited child process. Bytes are Fernet-sealed under `attachments/<space>/<id>` beside the DB;
  rows go with the thread, a private thread's owner leaving, or the space (`purge.py`), then
  `prune` deletes files without a row. Files in shared threads stay when their uploader leaves
  (like messages). The model gets a file in full only in the reply to its message (image/document
  blocks), afterwards a note with its id and `read_file` (this thread only). Never put file names
  or ids in log entries. `tests/test_attachments.py`.
- **Piggy banks** (`piggy_banks.py`) are the budget: a monthly amount, the categories that feed
  it and a leftover rule (`reset`, `rollover`, or `put_toward`
  something the space names; Piglet can't move money). Going over shows red and never comes out
  of next month; a move shifts money between two piggy banks for one month. Amounts, leftover rules
  and categories are versioned together by `effective_from` (`piggy_bank_amounts`) and removal is
  `removed_from`, so past months add up as they did. A category can feed several piggy banks: its purchases count toward the one someone sorts
  them into (`transactions.piggy_bank_id`, sticky) and toward none until then; proactive.py asks the space
  about each (`sort_questions`). A refund in a category several piggy banks share goes back where the purchase it
  refunds was sorted (same account, merchant, category and currency; set in sync.py), else it's asked
  about too; elsewhere it counts toward its category's piggy bank. `position` is the space's order (Piglet's lists, and everyone's home until they arrange their own); each member can
  reorder their own home (`piggy_bank_order`, `PUT /piggy-banks/order`, `piggy_views.in_order`: the ones they placed
  first in their order, then the rest in the space's order), which changes nobody else's. A purchase
  can be left out (`transactions.budget_excluded`, sticky like a category), or split across piggy
  banks (`splits.py`, `transaction_splits`: parts that add up to it, counted instead of its category,
  kept adding up through posting by sync). Members change piggy banks by
  accepting proposals, and sort a purchase themselves (`PATCH /transactions/{id}`, their own view only); `clean` validates when proposed and again when applied.
  `by_account` (Piglet's `budget_by_account`) splits each piggy bank's spending by account, so a card's
  share of the budget is separate from bills paid from checking. `income.py` puts a usual month's
  income (shared budget accounts) against the piggy banks, spending outside them and the space's
  goals. `forecast.py` projects shared checking day by day from detected paychecks, recurring bills,
  card payments, everyday spending and what people told Piglet to expect (`expected.py`: a paycheck's
  new amount over a stretch, or money on a day, by accepted proposal, with an audience like a memory;
  `card_payment_days`: the day someone likes to pay a card; a card plan's payment goes in as checking
  can spare it, keeping a cushion, and what doesn't fit is reported, never forced negative)
  (Piglet's `forecast` tool, a once-per-pay-period alert when it could run short). Both are home's one "Money this month" row and sheet (`MoneySheet.tsx`), which in a
  tight month leads with ways to make it work (each a question for Piglet, e.g. a goal's amount
  `just_this_month`) rather than warnings. A space's first budget month (`piggy_banks.first_month`)
  started partway through: no 80% or "could run short" alerts, and going over says it won't line up yet. `tests/test_piggy_banks.py`,
  `tests/test_income.py`, `tests/test_forecast.py`.
- **Goals** (`goals.py`) are piggy banks of `kind` `save` or `pay_down` (a card or loan to a target;
  a card's is a *payoff plan*: how far to bring it down a month, net of new charges and interest
  (`piggy_bank_amounts.amount_minor`), measured per statement cycle by what's owed now and counted
  from the statement before it began, paid off once nothing is carried from its statements
  (`card_statements`), with a log note on each new statement saying why it moved; a loan measures its
  balance; one plan can cover several cards (`goal_accounts`, same audience, extra to the highest
  APR first); a `funding_order` makes later goals wait quietly for earlier ones),
  never measured from spending: everything in `piggy_banks.py` reads only `kind = 'spend'`, so goals
  stay out of status, sorting, moves and recaps. A `save` goal normally draws on a **pool**
  (`account_id` NULL): it holds money *set aside* (nothing moves), the sum of its `goal_events`. The
  space's pool is its shared, in-budget, visible checking and savings; a private goal's pool is its
  owner's own private ones (`goals.pool`, latest `balance_snapshots`). Free = pool balance − all
  set-asides; a set-aside (by a person via `POST …/piggy-banks/{id}/set-aside`, or a proposal) only
  uses free money; when spending leaves the pool short, nothing shrinks: goals are covered in
  proportion and `GET /piggy-banks` returns `pools` with the shortfall. A `save` goal can instead
  follow one account's balance, and `pay_down` always does. Target and date are versioned in
  `piggy_bank_amounts`. A goal on a private account (or a personal pool) is private to its owner
  (`audience_user_id`) and can only be proposed in their private conversation; every read goes
  through `goals.visible_sql(scope)`, so a goal follows its account's visibility; alerts and notes
  go to `goals.audience_of`. Disconnecting an account deletes goals measured on it, never pool goals
  (their pool just changes); leaving deletes your private goals and their events. A spending piggy
  bank's leftover can be put toward a space pool goal (`leftover_goal_id`; `proactive.goal_leftovers`).
  Piglet proposes, a person accepts: `propose_goal` / `propose_remove_goal` and `propose_adjustments`
  (`adjustments.py`: set aside, take back, move, target, monthly amount, validated as a whole when
  proposed and again when applied, all or nothing, never mixing private and shared). The `goals`
  read tool reports pools. `tests/test_goals.py`, `tests/test_goal_pools.py` and the goal cases in
  `tests/test_visibility.py`.
- **Views** (`piggy_views.py`): how each person *views* the shared budget is theirs: per piggy
  bank and a default, `month` (default), `week` or `pay_period` (their pay schedule, per user in
  `pay_schedules`). A week or pay period shows its share of what's left: (what was left when it
  began) × (its days in the month) ÷ (days left in the month), minus what's been spent since, so it
  always adds up to the monthly budget; the math is in the module docstring and the doc. Only the
  session user's views are ever read (`GET /piggy-banks?view=month|week|mine`), alerts stay monthly,
  and views change only through `propose_my_view`, a proposal that belongs to the turn's requester
  (`proposals.owner_user_id`: only they decide it, it counts only in their attention list, no log
  note). `tests/test_piggy_views.py`, plus cases in `tests/test_visibility.py`.
- **Investments and liabilities**: a connection records what it was linked for (`connections.products`:
  banks are transactions + liabilities consent, "Connect investments" is investments only); sync pulls
  holdings (`holdings`, `securities`) and card/loan terms (`liabilities`) to match. Visibility is the
  account's, as everywhere. `tests/test_investments.py`.
- **Automations** (`automations.py`): scheduled log turns members accept from Piglet's proposals
  ("every Friday, what we spent eating out"); each runs read-only for the audience of the conversation it
  was made in, at most once per scheduled day (`proactive.automations_due`). `tests/test_automations.py`.
- **Recurring** (`recurring.py`): subscriptions and bills are re-detected from each account's
  history inside every sync's transaction. A series belongs to one account, so its visibility
  is that account's. `cancelled_by_user` series are never revived. `tests/test_recurring.py`.
- **Proactive** (`proactive.py`, `webpush.py`): an asyncio task on the server's loop ticks
  every minute. Alerts (budget 80%/100%, large charges, new recurring charges and price
  increases, reconnect, "which piggy bank?") are written from database
  values, never by the model; the weekly summary is an agent *log turn* (no thread, read-only
  tools, the space audience). Each claims a key in `alerts_sent` in the same transaction as
  its log entry (at most once). An entry's audience is the audience of the data it's about,
  and push goes only to the people that audience includes. Push endpoints are allowlisted
  push-service hosts (SSRF guard), and payloads carry a title, a short preview and an /app/ URL.
  An expired session's subscriptions get nothing. Piglet's replies and people's
  shared messages are pushed too (`message_push.py`), except to the author and anyone with the app open.
- **Frontend** (`web/`): React 19, Vite and
  Tailwind v4. `screens/Home.tsx` holds home, the log, threads and drafts. Home (the default
  once a bank is connected) is the piggy banks: every one in a grid (`PiggyHome`), the quiet "to sort" and
  Subscriptions & bills rows, and one attention line over the composer. What "needs you" is one list
  (`needsYou`): your banks to reconnect (`/me`), proposals you can decide (`GET /attention`, which shares
  its rule with `conversation.pending_proposals`) and unanswered "Which piggy bank?" log entries; "new" is
  entries newer than the per-space last-seen mark in localStorage. Tapping the line when something needs
  you opens `components/log/AttentionSheet.tsx`, which handles each in place (the thread's own
  `ProposalCard` with the server's summary, `SortButtons`, Reconnect) and closes when the list is empty;
  with only new entries it opens the log. Long-pressing a pig picks it up to drag it elsewhere
  (`hooks/useGridReorder.ts`: pointer and touch events, no library; tiles move by inline transforms and
  settle with a FLIP, so leave `data-reorder-id` on the tiles and `data-pig-id` on the drawings); a plain tap
  still opens its sheet. Focusing the composer (or that tap) switches to the log in one motion (`lib/fly.ts`: the pigs lift away and the log rises in; the log has no pigs); "Done",
  Escape or closing the keyboard empty goes back. Without a bank there's only the log. On desktop (≥1024px,
  `hooks/useDesktop.ts`) home has the whole width with the composer floating at its foot; focusing it grows
  the log (or a draft or conversation) up out of it as a modal (`.desk-log`; Escape goes back a step, the
  backdrop closes it), sheets open as centered modals (`styles/piglet.css`), Settings lists its
  three parts (the space, you, About; `SettingsPanels section`), Escape closes the top one and ⌘K or `/`
  focuses the composer; phones are unchanged. `?view=log` (Piglet's
  notifications) and `?thread=` land on the log; conversations go back to whichever they opened from. `hooks/useThread.ts`
  follows turns from anyone in the thread and merges live SSE events (`lib/stream.ts`).
  Brand colors are overrides in `styles/piglet.css`, and `globals.css` holds the
  shared base styles. The mark is defined once in `brand/render.py`, which also renders the icons.
  Proposal cards must render the server's `summary`, never model text. Markdown links are
  links only inside the app (`MARKDOWN_COMPONENTS` in `MessageBubble.tsx`; use it for every
  Markdown render); any other URL shows as plain text. The CSP lives in
  `server.py` (`CSP`; `blob:` images are the composer's photo previews). Plaid Link must load from Plaid's CDN. Banks with their own sign-in
  (OAuth) return to `/app/oauth` (`Settings.plaid_redirect_uri`, which must be in the Plaid
  Dashboard's Allowed redirect URIs), where `screens/OAuthReturn.tsx` resumes Link.
- **App lock** (`passkeys.py` `require_unlocked`, `lib/lock.ts`, `LockScreen.tsx`): every `/app/api`
  route except the passkey ones needs the session unlocked by a passkey check in the last minute
  (`LOCK_SECONDS`); requests (and the app's keepalive while it's on screen) keep it open. The app
  calls `POST /session/lock` when it starts, so opening fresh or returning after a minute away (only when
  `me.passkeys.required`, i.e. the server enforces the lock) shows the lock screen (403 `{"code": "locked"}`; the request
  waits for the unlock and retries). Live streams end once the session locks. A new route is lockable
  unless it's part of unlocking. The lock and step-up apply only to people in at least one standard
  (real) space (`Passkeys.applies`, also `me.passkeys.required`): someone only in demos, or in no space,
  is never asked for a passkey; once they create or join a real space the whole session locks, demo
  included (the lock is per session, not per space). `tests/test_passkeys.py`.
- **Passkeys** (`passkeys.py`): sensitive actions call `step_up` in `server.py` and need a
  WebAuthn check (user verification required) in this session within 5 minutes, else 403
  `{"code": "passkey_required"}`; the app's sheet (`PasskeyPrompt.tsx`) runs Face ID and
  `sendJSON` retries. Add `step_up(c)` to any new sensitive route (it's a no-op for someone only in
  demos, per `applies`; removing a passkey always asks). Tests use a software
  authenticator (`tests/test_passkeys.py`).
- **Privacy** (`privacy.py`, `privacy.html` at `/app/privacy`, `terms.html` at `/app/terms`, and the public home page `landing.html` at `/`, which Google's
  consent-screen review reads): people agree to
  the terms and policy (one `POLICY_VERSION`) before anything is collected; creating or joining a space and connecting a
  bank call `consent(c)` in `server.py`. The policy's retention promises are code: disconnecting
  a bank deletes its data, and `purge.delete_account` deletes an account. Keep the page true when
  you change what's collected, who receives it or how long it's kept, and bump the version if
  people should agree again. `RETENTION.md` is the retention schedule; `retention.sweep` (hourly,
  from the proactive loop) deletes operational records past it. `tests/test_privacy.py`.
- **Sign-in** (`webauth.py`): allowed are the operator's access list (`ALLOWED_EMAILS`, `*` for
  anyone, plus `access_grants` managed with `piglet-admin access add|remove|list`, `access.py`: level
  `full` creates real spaces, `demo` only tries the demo), people in a real space, and people with a
  live invite (`spaces.may_use_app`, rechecked per request, so removing a grant signs someone out on
  their next request unless something else admits them). `DEMO_ENABLED` is a mode (`Settings.demo_mode`):
  `open` (default, also `true`) lets anyone verified in for a demo, `list` only the access list,
  `off` (also `false`) none. `tests/test_access.py`. Google `sub` is bound on first sign-in. Signing in never joins a space; the
  app shows first-run setup (`screens/Setup.tsx`) until you create or join one. Pending sign-in
  state (state + PKCE verifier) lives only in a Fernet-sealed cookie, never a server-side table.
  A push subscription belongs to the session that made it (`push_subscriptions.session_hash`): a
  trigger deletes it when that session row goes, and the app's sign-out also unsubscribes the device.
  On start the app re-sends the browser's existing subscription (`lib/push.ts` `relinkPush`), which
  moves it to the new session; it never subscribes anew (that's Settings > Notifications).
- **Demo spaces** (`demo.py`): anyone signed in gets one space of their own (`kind = 'demo'`)
  seeded with made-up data dated from today, through the normal sync, proactive and proposal
  code. A pretend partner, Jordan (`users.stand_in`), can never sign in and is never pushed to;
  their card is private. Demo banks (`provider = 'demo'`, no token) never sync or touch Plaid.
  Demos refuse invites, member changes and bank actions (403 `{"code": "demo"}`; use
  `refuse_in_demo` on any new route that would), use `DEMO_AGENT_MODEL`, and are swept after
  30 days unused (also after someone's grant is removed; it isn't deleted then). Creating a real
  space needs full access (`may_create_space`; anyone, with demos off). `tests/test_demo.py`.
  In the app (`components/demo/Demo.tsx`): a "Demo" chip in the header opens a sheet (reset, delete,
  start your own); Connect bank, member management and bank actions are hidden; Invite becomes a
  share link to try Piglet; `DemoRestricted` (lib/api.ts) carries the server's message.
- **Onboarding**: first-run setup (`screens/Setup.tsx`) says what Piglet is, then offers invites,
  "Try the demo" and (with `can_create_space`) "Start a space"; the spaces sheet has the demo too.
  A newcomer to a real space gets a "Getting started" sheet once (`components/log/GettingStarted.tsx`; Settings reopens it):
  steps about the requesting member only, so joiners get their own (`spaces.getting_started`, in
  `GET /spaces/{id}`; none in a demo), dismissed per member (`memberships.getting_started_dismissed_at`,
  `POST /getting-started/dismiss`). `tests/test_getting_started.py`.
  Joining by invite (`memberships.invited`): `accept_invite` writes one welcome note in the same
  transaction (`welcome.py`, label `welcome`, private to the joiner, built from the space audience's
  scope: names, shared-account count, piggy banks), and the log starts at `space.joined_at`, with older
  entries behind "Earlier in {space}" (`Home.tsx`; `GET /log` pages with `more` and `earlier`;
  `conversation.log_page`). Never for whoever made a real space; a demo visitor counts as having
  joined a day before it was seeded (`demo.JOINED_AGO`). `tests/test_welcome.py`.
- **Logging**: `logs.log_event(logger, level, event, **fields)`. Never log access tokens,
  public/link tokens, or transaction/balance payloads.

## Dev tooling

`.mcp.json` registers Plaid's sandbox dev MCP server (`scripts/plaid-mcp.sh`, which reads the
keys from `.env` and refuses unless `PLAID_ENV=sandbox`). Use it for Plaid questions
(`search_documentation`) before web searches, because Plaid's support site blocks fetches.
Use `simulate_webhook` to test webhook handling and `get_sandbox_access_token` for scratch
Items. Its doc search sends query text to Plaid's bot at hello-finn.herokuapp.com, so never
put keys or real data in a query.
