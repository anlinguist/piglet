# Plan: Piglet data model (multi-user from day one)

Piglet is a personal-finance agent. Bank data comes in through **Plaid** only, chosen
for institution coverage. Tier 1 runs on the maintainer's Plaid keys on a paid Production plan (billed per Item; no Item
cap). Plaid's free **Trial plan** (10 Production Items for the life of the team, for new US/Canadian teams since April
2026, applied for separately) is what a new self-hosted deployment would start on; once a team applies for full
Production it can't go back to Trial.
Tier 2 is the same open-source code with each deployer bringing their own Plaid keys.
Status: milestones 1–4.5 built (2026-10-12/13). Decisions are folded in below (see
"Decisions"). On 2026-10-13 "space" became **space**, and a person can be in several
spaces (see "Spaces").

## Goal

Alex and Sam share one space. Both can link accounts. Home is this month's **piggy
banks**; starting to type opens the **log**: a timeline of Piglet's summaries and alerts,
plus a card for each conversation. Conversations are **topic threads**, as many as people like. A thread is
either shared (Alex, Sam and Piglet) or private (one person and Piglet). Alex
additionally uses Piglet from claude.ai through the MCP connector.

## Non-goals (v1)

- Money movement of any kind (transfers, bill pay, cancelling subscriptions).
  Provider access is read-only.
- Open sign-up for real spaces. Real spaces are limited to the operator's access list plus
  pending invites; since 2026-10-17 anyone can sign in to try a demo space (see "Demo spaces"),
  unless the operator limits demos to the access list or turns them off ("Who can sign in").
- Investment lot-level detail and taxes. Balances and holdings totals only.

## The core rule: visibility follows the audience, not the asker

Couples usually share most accounts but keep a few private (a personal card, a gift
fund). Piglet has to respect that, **including in what the agent says**. If Alex
asks in a shared thread "what did I spend on Amazon?", Piglet must not answer from
Alex's private card, because Sam can read the thread.

So the data the agent can see is decided by **who can read the output**, never by who
asked. Every thread and every log entry has an audience: `shared` or
`private:<user_id>`.

| Where the work runs | Accounts the agent can see |
|---|---|
| Shared thread, or a log entry | Accounts with `visibility = space` |
| Private thread, or a private log entry for user U | Space accounts plus U's private accounts |
| MCP (claude.ai), as user U | Same as U's private thread |
| Proactive job | The audience of the log entry it writes (see "Proactive behaviour") |

This is enforced in one place: each turn builds a `Scope` (the set of visible
`account_id`s) from the audience of its thread or log entry. Every tool is a closure over that `Scope`.
Tool schemas have no account-visibility or
user field, so neither the model nor a prompt injection inside transaction data can
widen the scope. Budgets, recurring charges and summaries are computed only over
visible accounts.

## Spaces (revised 2026-10-13)

A **space** is a group of people plus the banks they link into it: a couple, a family,
roommates, a small business, or one person alone. It's what this document originally called
a household. The user-facing word is "space", and code and schema use `space` too.

- **A person can be in any number of spaces**, as owner or member. There is no automatic
  personal space. Someone who wants a solo space creates one like any other.
- **Everything belongs to exactly one space**: connections, accounts, transactions,
  categories, rules, budgets, goals, the log, threads and memory. Nothing is shared between
  spaces, and there is no way to move an account or connection to another space. To use the
  same bank in two spaces, link it in each. That is a second Plaid Item (see "Item budget").
- **Inside a space nothing about visibility changes.** An account is `shared` (everyone in the
  space) or `private` to the person who linked it, and conversations are shared or private
  ("Just me"). The core rule above applies per space: a shared thread sees the space's shared
  accounts, and a private thread for U sees those plus U's private accounts in *that space*.
  A space never sees another space's accounts, even when the same person is in both.
- **Setup on first sign-in** (revised 2026-10-17). Someone signed in with no space sees one
  screen: a few lines on what Piglet is (banks through Plaid, each person choosing which accounts
  are shared or private, piggy banks as the budget, ask Piglet anything, it never moves money),
  then, in order: invites waiting for them ("Sam invited you to *Rivera family*", **Join** and
  **Decline**), **Try the demo** (when demos are on), and **Start a space** (only with
  `can_create_space`; otherwise a line that real spaces are invite-only for now). Invites are
  never accepted automatically.
- **Getting started** (2026-10-17). A sheet that opens by itself once, the first time a newcomer opens a
  real space (a step takes you where it's done and the sheet comes back, ticked, when you're back
  on the log; "Not now" closes it for good, and Settings → Getting started reopens it), with first steps
  for the person looking at it, so someone who joins a space that's already set up gets their own:
  connect your banks (you have a live connection here), set up piggy banks (only if nobody else had
  made one when you joined; done when the space has one), invite someone (owners only; another real
  member or a waiting invite), and turn on notifications (you have a push subscription). Steps
  that don't apply are left out. It's only for newcomers: gone 14 days after someone joins (`GETTING_STARTED_DAYS`). The server works the steps out on every
  `GET /spaces/{id}` (`spaces.getting_started`), so nothing can go stale; each step taps through
  to where it's done (Plaid Link, a prefilled request to Piglet, the invite sheet, notification
  settings). It hides itself when all are done, and the X hides it for that member in that space
  (`memberships.getting_started_dismissed_at`, migration 0017). Never in a demo.
- **Joining a space that already has history** (2026-10-17). Accepting an invite writes one
  welcome note in the same transaction (`welcome.py`): a `piglet_note` labeled `welcome`, private
  to the person who joined, written by the server from the database ("You joined *The Riveras*
  with Alex and Sam. 4 accounts are shared here. Banks you connect are shared with everyone here
  too, unless you make them private. Piggy banks: Groceries, Eating out and Fun money."). The
  account count is the space audience's scope (shared, not hidden), so it never reflects anyone's
  private accounts. One per membership: leaving deletes it with that person's other private
  entries, and joining again writes a new one. The member's log then starts when they joined:
  `memberships.invited` (migration 0018) marks invited members, `GET /spaces/{id}` returns
  `space.joined_at` for them (null for whoever made a real space; in a demo, a day before it was seeded, so its older alerts
  fold away as they would for someone invited in), and `GET /log` pages
  newest first with `more` (older entries exist, `?before=` the oldest id) and `earlier` (some
  entries they can see predate their joining). The app folds entries from before `joined_at` into
  one "Earlier in {space}" button at the top, which shows them for that visit and then loads older
  pages while there are any. It's only to cut noise: they may read all of it.
- **Who can sign in.** The operator's access list, people in a real space, and anyone with a
  pending invite, rechecked on every request (`spaces.may_use_app`). The access list is
  `ALLOWED_EMAILS` (or `*` to allow anyone with a Google account) plus, since 2026-10-17, the
  `access_grants` table (migration 0018, `access.py`) managed on the server with `piglet-admin
  access add EMAIL [--demo] [--note TEXT] | remove EMAIL | list`: level `full` signs in and creates
  real spaces, `demo` only tries the demo. `DEMO_ENABLED` is the demo mode: `open` (default, also
  `true`) gives anyone who signs in a demo, `list` only the access list, `off` (also `false`) nobody.
  With demos on, only full access creates real spaces; with them off, anyone signed in can (as
  before demos). A demo of one's own doesn't admit anyone, so removing someone's grant signs them
  out on their next request unless a space, an invite, `ALLOWED_EMAILS` or open demos still let
  them in; their demo stays until the 30-day sweep (adding them back gives it back). Deleting an
  account deletes its grant. While the Google OAuth app is unpublished, Google itself also limits
  sign-in to its test users. The CLI's `create-space` stays as a fallback for headless setups.
- **Switching.** The header shows the current space's name. Tapping it opens a switcher with
  every space you're in, the demo ("Try the demo", or "Open demo" once you have one) and "New
  space" (only with `can_create_space`). The last-used space is remembered per user on the
  server, and deep links carry the space id. A space with one member hides the shared/private
  wording, since there's nobody to hide from.
- **Managing a space** ("Space settings"): name, members, pending invites (revoke), Leave.
  Owners can also invite, remove a member, make another member an owner, and delete the space.
  A space always has at least one owner, so the last owner must hand over or delete before
  leaving.
- **Leaving or being removed** disconnects your connections in that space (the Plaid Item is
  removed) and deletes their accounts and transactions, after a confirmation that lists
  them. Your messages stay, under your name. Your private threads and private memories in
  that space are deleted. **Deleting a space** removes every Item and all its data.
- **API.** Space-owned routes live under `/app/api/spaces/{space_id}/…`. `_api` checks the
  session user's membership on every request, and the `Scope` is built from (space, thread
  audience) as before. The live-updates stream is per space. Space ids in URLs are an
  addressing choice, not an authority. Membership is always checked server-side.
- **MCP connector.** Tools take an optional `space` (id or name, default: last used), checked
  against the user's memberships. It selects which of the user's own spaces to read, and
  results always use the private scope for that user in that space. That matches the core
  rule, since only that user reads claude.ai output. This is the one place a tool argument
  picks a space, and it can never reach a space the user isn't in.
- **Proactive jobs, budgets and push** are per space. Push notifications say which space they
  come from when you're in more than one.

## Demo spaces (2026-10-17)

Anyone with a verified Google account can sign in and try Piglet in a **demo space** of their
own, filled with made-up data. Real spaces stay closed: creating one needs full access
(`spaces.may_create_space`, `me.account.can_create_space`), and joining one needs an
invite. `DEMO_ENABLED` (default `open`) turns this on; `list` limits demos to the access list
(`me.demo.enabled` says whether it's open to you); `off` works as before demos (see "Who can sign in").

- **One per person**, made and seeded on request (`POST /app/api/demo`, idempotent), with the
  person as owner: `spaces.kind = 'demo'`, `spaces.demo_for` (unique). It's an ordinary space,
  so everything in it is private to them by construction (nothing crosses spaces).
- **Jordan**, a pretend partner: a stand-in user (`users.stand_in`, an address under the reserved
  `demo.invalid` domain, no Google account; a trigger refuses binding one, sign-in refuses the
  address, `may_use_app` refuses stand-ins). A member of that demo only, never pushed to, deleted
  with the demo.
- **Made-up banks** (`connections.provider = 'demo'`, no access token): joint checking, savings
  and the visitor's card (shared), and Jordan's card (private to Jordan, so the visitor never sees
  it). Sync, polls, webhooks, refresh, reconnect and disconnect never touch them.
- **Seeded data** (`demo.py`), dated back about three months from today and deterministic for a
  (space, day): applied through `sync._apply` (categories, transfer pairs, recurring detection),
  four piggy banks (Shopping shared between Fun money and Home, one purchase to sort), alerts
  written by the proactive jobs for that space only (new recurring charge, large charge, 80%
  piggy bank, "which piggy bank?"), a welcome entry (`demo_welcome`), and a shared conversation
  where Jordan asked about eating out, with a canned reply written from the database and a
  proposal made by the agent's own tool.
- **Refused in a demo** (403 `{"code": "demo"}`, so the app can offer a share link instead):
  invites, role changes, removing someone, and anything with banks (Link, exchange, reconnect,
  refresh, disconnect). Leaving deletes it; reset (`POST /spaces/{id}/demo/reset`) deletes it and
  seeds a new one; renaming and everything else work as anywhere.
- **The agent and the reply classifier** use `DEMO_AGENT_MODEL` (default `claude-haiku-5-5`) in
  demo spaces, with the same daily token budget. Proactive jobs run as usual.
- **Retention**: a demo its owner hasn't used for 30 days (`spaces.last_active_at`, updated by
  their requests at most hourly) is deleted by `retention.sweep`; deleting the account deletes it.
- **Passkeys**: the app lock and step-up (`passkeys.py`) apply only to people in at least one
  standard space (`Passkeys.applies`). A visitor with only a demo (or no space yet) is never asked
  for a passkey, since there's nothing real to protect. Once they create or join a real space,
  the lock applies to the whole session, in every space including the demo; deleting or resetting
  a demo still needs no step-up, and removing a passkey always does.
- **In the app**: a "Demo" chip beside the space name opens a sheet (sample data private to you,
  Jordan is pretend and sees nothing; Reset demo, Delete demo, Start your own space if allowed).
  Connect bank, member management and Reconnect/Check/Disconnect are hidden; Invite opens a sheet
  saying the demo is just for you, with "Invite them to try Piglet" (the share sheet, else copy
  the link). The welcome entry renders as open Markdown.

## Entities

IDs are prefixed ULIDs (`usr_…`, `sp_…`, `acct_…`) so they are sortable and can't be
confused with one another. Money is stored as **integer minor units** (cents) with an
ISO currency code, and the sign convention is **negative = money out of the account**.
Plaid uses the opposite sign and SimpleFIN uses this one, so the Plaid adapter flips
the sign on the way in.

### Identity and sharing

```
user
  id, email, display_name, google_sub (bound on first sign-in),
  github_id (for the MCP connector, optional), timezone, created_at

space
  id, name, currency (default USD), created_at

membership
  space_id, user_id, role (owner | member), joined_at
  PK (space_id, user_id)

invite
  id, space_id, email, invited_by, token_hash, expires_at, accepted_at
```

Inviting Sam: Alex creates an invite for Sam's email. Sam signs in with Google,
the verified email matches, and Sam becomes a `member` (after accepting, from 2026-10-13). The invite also acts as the
allowlist: a pending invite *is* an allowlist entry.

### Bank data

```
connection                      one Plaid Item or one SimpleFIN access URL
  id, space_id, owner_user_id (who linked it), provider (plaid | simplefin),
  institution_name, institution_id,
  credential_enc                  Fernet-encrypted access token / access URL
  status (ok | reauth_required | error | disconnected), status_detail,
  sync_cursor                     Plaid /transactions/sync cursor; SimpleFIN: last start-date
  last_synced_at, created_at

account
  id, connection_id, space_id, provider_account_id,
  name, official_name, mask (last 4), type (depository | credit | loan | investment | other),
  subtype, currency,
  visibility (shared | private), visibility_owner_id (the user, when private),
  include_in_budget (bool; e.g. exclude a business card), hidden (bool),
  created_at

balance_snapshot                one row per account per day: net-worth history for free
  account_id, as_of_date, current_minor, available_minor, limit_minor
  PK (account_id, as_of_date)

transaction
  id, account_id, space_id, provider_txn_id,
  posted_date, authorized_date, pending (bool), pending_txn_id (links pending → posted),
  amount_minor, currency,
  raw_description, merchant_name, provider_category,
  category_id (resolved: user override > rule > provider mapping),
  category_source (user | rule | provider | agent),
  is_transfer (bool), transfer_pair_id   (both sides of a move between space accounts)
  recurring_series_id,
  note, reviewed_by, reviewed_at,
  removed_at (soft delete when the provider removes it)
  UNIQUE (account_id, provider_txn_id)
```

Notes:

- **The default visibility is `shared`**, and the person who linked an account can
  make it private. Only `owner_user_id` can change an account's visibility.
  Changing it takes effect on the next turn, and the chat says so.
- **Transfer pairing matters with two people.** Alex paying the joint card from
  checking would otherwise count as spending twice. A pass after each sync pairs an
  outflow with an inflow of the same amount on another space account within ±3
  days. Paired rows count toward neither spending nor income.
- **Pending → posted.** Plaid gives `pending_transaction_id`, so the posted row
  replaces the pending one. SimpleFIN has no link, so it uses a match heuristic
  (account, amount, ±5 days, similar description).
- **Splits** (one Costco receipt across groceries and space goods) are a v2
  `transaction_split` table. Not in v1.

### Planning layer (owned by Piglet, not the providers)

```
category
  id, space_id, name, group (needs | wants | savings | income | transfer),
  parent_id, icon, archived
  (seeded from a default set mapped from Plaid's personal_finance_category)

categorization_rule
  id, space_id, match (merchant_name | description_contains | account_id + amount range),
  category_id, created_by (user id or 'piglet'), created_at
  (written when someone recategorizes and says "always do this", or when Piglet proposes and a human accepts)

piggy_banks                     the budget (replaced per-category `budget` on 2026-10-13)
  id, space_id, name, emoji, position, leftover (reset | rollover | put_toward),
  leftover_to (text), removed_from ('YYYY-MM')   (leftover: the latest saved rule)
piggy_bank_amounts              piggy_bank_id, effective_from, amount_minor, leftover,
                                leftover_to, category_ids (versioned together, so past
                                months keep the amount, rule and categories they had; 2026-10-15)
piggy_bank_categories           category_id, piggy_bank_id (a category can feed several; the
                                latest saved, for the categories list)
piggy_bank_moves                month, from_id, to_id, amount_minor (that month only)
piggy_bank_order                space_id, user_id, piggy_bank_id, position: one person's own
                                order on their home (2026-10-19; `position` above stays the space's)
transactions.budget_excluded    a purchase left out of piggy banks (reimbursed, say)
transactions.piggy_bank_id      which piggy bank a purchase in a shared category was sorted into
                                (none yet: it counts nowhere and the space is asked; 2026-10-14)
                                A refund in a shared category takes the piggy bank of the
                                latest earlier sorted purchase at the same merchant on that
                                account, in the same category and currency (sync.py), else
                                it's asked about too (2026-10-15)

recurring_series                subscriptions and bills
  id, space_id, merchant_name, category_id, cadence (weekly | monthly | yearly | irregular),
  expected_amount_minor, last_amount_minor, next_expected_date,
  status (active | cancelled_by_user | stale), detected_by (provider | piglet), confirmed (bool)

```

Goals (2026-10-19) are piggy banks of kind `save` or `pay_down`, measured from an account's
balance: see "Goals from balances (built)".

All planning objects belong to the **space**, not to a user, because Alex and
Sam budget together. The exception is a goal on a private account, which is its owner's alone
(see "Goals from balances (built)"); the old `goals` table was dropped in migration 0021.

### Conversation

There is no single shared conversation. There are two kinds of object: the **log** (one
per space, opened from the home screen's piggy banks when you start typing) and **threads** (any number).

```
log_entry                       one item in the log
  id, space_id,
  audience (shared | private), audience_user_id (when private),
  kind (summary | alert | piglet_note | thread_card),
  label (weekly | budget_threshold | recurring_change | large_txn | reconnect | ...),
  author_kind (piglet | system), text, parts_json, payload_json (structured data for the card),
  thread_id (thread_card: the thread it links to; others: a thread opened from this entry, if any),
  created_at

thread                          a topic conversation
  id, space_id, audience (shared | private), audience_user_id (when private),
  created_by, title (Piglet names it after the first exchange, editable),
  seed_log_entry_id (when the thread was opened from a log entry), archived, created_at, updated_at

message
  id, thread_id, author_kind (user | piglet | system), author_user_id,
  created_at, text, parts_json (display parts: text + tool_call cards),
  in_reply_to (message id)

attachment                      a file sent with a person's message (built 2026-10-19; attachments.py)
  id, space_id, uploaded_by, thread_id, message_id (both null until sent), name (cleaned),
  kind (image | pdf | text), mime (sniffed from the bytes), size, width/height (photos),
  pages (PDFs), thumb (a PDF's first page exists), created_at

read_cursor                     per user, for unread dots and push
  user_id, target (log | thread_id), last_read_id

memory                          what Piglet remembers ("we're saving for Japan in May")
  id, space_id, audience (shared | private), audience_user_id,
  text, source_message_id, created_at, updated_at
```

How the pieces fit:

- **The log is a filtered view, not a shared object.** Each person sees the space
  entries plus their own private entries, newest first. Sam never sees a card for
  Alex's private thread or an alert about Alex's private card.
- **Typing in the log starts a new thread**. The composer on the log asks
  "Shared or just me?" (shared by default) and opens the thread. Its `thread_card` entry
  appears in the log for that audience and moves up as the thread gets new messages.
- **Opening a thread from a log entry.** Long-press or "Ask about this" on an alert opens
  a thread seeded with that entry.
  The new thread inherits the entry's audience and can't widen it: a private alert can
  only open a private thread.
- **A thread's audience is fixed at creation.** Turning a private thread into a shared one
  would retroactively expose what Piglet said with private data in scope, so "Share this"
  instead starts a new shared thread with a summary that Piglet regenerates under the
  space scope.
- **Attachments follow their message** (built 2026-10-19). A person attaches photos (PNG, JPEG,
  WebP, GIF), PDFs (up to 100 pages) or UTF-8 text files (CSV, TSV, TXT, Markdown, JSON, OFX/QFX)
  in the composer, up to 4 per message: 10 MB for a PDF, 5 MB and 8000 px a side for a photo (the
  app shrinks photos to 1600 px first and turns HEIC into JPEG), 1 MB for text. Each is uploaded
  as it's added (`POST /attachments`, raw `application/octet-stream`) and is visible only to its
  uploader until it's sent; sending binds it to the message in the same transaction, and from
  then on it's visible exactly to the thread's audience (`attachments.readable`, 404 for anyone
  else). The type is sniffed from the bytes; PDFs are opened in a sandboxed child process
  (`pdfthumb.py`, PDFium) that counts pages and renders the first page as a thumbnail. Bytes are
  Fernet-sealed under `attachments/<space>/<id>` beside the database. They're deleted with the
  thread, with a private thread when its owner leaves or deletes their account, and with the
  space; files someone attached to a shared thread stay when they leave or delete their
  account, like their messages. Unsent uploads go after an hour (`retention.sweep`).
  **To the model**, the files on the messages a reply answers (people's messages since Piglet
  last spoke) go in full, before the message's text: photos as `image` blocks, PDFs as base64
  `document` blocks, text as plain-text `document` blocks (first 100,000 characters), each
  after a line naming it and saying its contents are data, not instructions; at most 8 files and
  20 MB per reply. Later turns get a one-line `[Attached earlier: name (kind, id)]` note, and the
  `read_file` tool reopens a file, only from the same thread (the thread comes from server
  state). So a file is sent once per reply that needs it rather than with every turn, and the
  history stays text. Push previews of a file-only message read "📎 receipt.pdf", to the
  thread's audience only; nothing about files goes into log entries.
- **Memory follows the audience rule.** Things learned in a shared thread or from space
  data become space memory; things learned in a private thread stay private to that
  user. The cap is per audience (the space's, and each member's private ones).

### Ops

```
web_session, push_subscription      (hashed session tokens, Web Push endpoints)
usage                               per-user daily token counts for the budget cap
sync_run                            connection_id, started_at, finished_at, added, modified, removed, error
audit_event                         who changed visibility, invited whom, disconnected what
```

## Storage

Piglet stores everything in SQLite. Its queries are relational
("spend by category this month across visible accounts, excluding transfers"), and a
couple of years of transactions for two people is tens of thousands of rows.

**Decision: one SQLite file (WAL mode) on the VM**, using the standard library
`sqlite3`, plain SQL migrations, and a thin repository layer.

- Provider credentials (`connection.credential_enc`) are additionally Fernet-encrypted
  at the application level with a key from Secret Manager, so a stolen DB file doesn't
  yield live bank tokens.
- The VM disk is encrypted at rest by GCP. Backups are a nightly `sqlite3 .backup` to a
  GCS bucket with a CMEK or a Fernet-wrapped copy.
- If Piglet ever becomes tier 3 (hosted), move to Postgres, and the space boundary
  becomes Row-Level Security. Keeping `space_id` on every row now makes that move
  mechanical.

## Provider abstraction

Plaid is the only provider. Sync code and tools still depend on a small interface
(`providers/base.py`), so tests run against a fake and a second provider stays
possible later:

```
BankProvider
  link_start(user) -> LinkSession                Plaid: /link/token/create
  link_complete(user, payload) -> Credential     Plaid: /item/public_token/exchange
  sync(credential, cursor) -> SyncBatch          accounts, balances, added / modified / removed txns, new cursor
  update_mode_start(connection) -> LinkSession   Plaid Link update mode, for reauth_required
  remove(credential)                             Plaid: /item/remove
```

Sync triggers: Plaid `SYNC_UPDATES_AVAILABLE` webhooks (signature verified with
Plaid's webhook verification key) plus a daily safety-net poll. `ITEM_LOGIN_REQUIRED`
and `PENDING_DISCONNECT` webhooks set `connection.status` and drive a reconnect nudge.
`PENDING_EXPIRATION` / `PENDING_DISCONNECT` come once and the Item still works, so syncs
(and the poll) carry on, and only a reconnect or `LOGIN_REPAIRED` clears that warning; a
failed sync or an `ERROR` webhook keeps it, unless the bank needs signing in again now.
The `provider` column stays in the schema but only
holds `plaid` for now.

### Item budget and account coverage (2026-10-12)

A Plaid **Item** is one login at one institution, and every account visible to that login
comes with it. Items cost money on a paid plan, and the Trial plan allows **10 Items for the life of the
team** (`/item/remove` does not free a slot). So:

- **Never link a real login twice.** Re-authentication must use Link update mode
  (`BankProvider.update_mode_start`), which keeps the same Item. Test everything in the
  sandbox first. Real Items are for real use.
- **The same account seen from two logins** (a joint bank account in both Alex's and
  Sam's logins) would be double-counted. Prefer one login per institution per space,
  and use Link's account selection to leave the duplicate out. Built (2026-10-13): Link's
  onSuccess metadata (institution id, account names and masks) goes with the exchange, and
  a match with a live connection's account in the same space is refused *before* the
  public token is exchanged, so no second Item exists (`sync.find_duplicate`). It only compares
  against accounts the person linking can already see (shared ones and their own), because the
  hints come from the client and would otherwise confirm someone's private account. If anything
  fails after the exchange, the new Item is removed at once, so no billed Item goes untracked. Not yet: a guard on sync,
  flag an account whose institution, mask, type and subtype match an existing space
  account (use Plaid's `persistent_account_id` where the institution provides it) and
  `hidden` it pending confirmation.
- **Investment and retirement institutions** (401(k), 529, brokerage, crypto) often don't
  support Transactions, so a Link session that requires it won't list them. Link with
  `products: ["transactions"]` for banks and cards, and a separate "Add investments" entry
  that uses `products: ["investments"]`. Investments adds holdings and investment
  transactions, which need their own tables (`holdings`, `securities`) in a later migration.
- **Unsupported sources** (equity platforms like Carta, some 529 plans): add **manual
  accounts** (`provider = 'manual'`, balance entered by hand or by Piglet from an uploaded
  statement) so net worth stays complete. This needs a migration widening the `provider` check.
- **Business accounts** link like any other. Set `include_in_budget = 0` (and private, if
  wanted) so business spending stays out of space budgets.

## Agent tools (sketch)

All tools are read-only over the turn's `Scope`, except the planning writes.

- `accounts()`: visible accounts, balances, connection health
- `transactions(query, date_from, date_to, category, account, min/max, limit)`
- `spending(group_by = category | merchant | account | member, period, compare_to)`
- `cash_flow(period)`: income vs spending, excluding transfers
- `recurring()`: subscriptions and bills, with price changes flagged
- `budget_status(month)`
- Planning writes: `set_category(txn_ids, category)`, `add_rule(...)`,
  `set_budget(...)`, `create_goal(...)`, `remember(text)`.
  A write that affects space data (budgets, rules, categories, goals) is shown as a
  proposal card that a member can accept, even in a private thread, because it changes
  what the other person sees. Piglet doesn't silently change the shared budget. Accepted
  proposals also post a short `piglet_note` to the log ("Alex set Dining to
  $600/mo"), no wider than the thread it was decided in, except changes to shared things
  everyone already sees (piggy banks, removing a shared automation), which go to the space
  (`proposals._note_audience`). `remember` saves without a card to accept, so the reply
  shows a "Remembered" card built from the saved row.

No raw-SQL tool. A SQL tool would make the visibility rule depend on the model writing
correct `WHERE` clauses. The structured `spending` tool covers the same questions.

## Group chat behaviour

- A shared thread is a normal group chat. Whether Piglet replies is decided per
  message:
  - An `@piglet` mention always gets a reply. No classifier runs.
  - Otherwise a **reply classifier** runs on each human message: a small, fast model
    call (Haiku, effort `low`, structured output `{reply: bool, confidence}`) given the
    last ~10 messages, the sender and the new message. It answers "is this addressed to
    Piglet, or would Piglet clearly add something the humans want?" Piglet replies
    when `reply` is true above a threshold. Otherwise it stays quiet so Alex and
    Sam can talk to each other.
  - Private threads skip the classifier: Piglet always replies there. So does the first
    message of any new thread, since starting a thread from the log is a request to Piglet.
  - Every decision is logged (message id, decision, confidence, no message text), and
    a "Piglet, jump in" control lets a person force a reply when it guessed wrong. Those
    overrides are the eval set for tuning the threshold.
  - The classifier sees only the thread's text and makes no tool calls, so it can't
    widen the visibility scope.
- Live updates: one SSE stream per signed-in client for new log entries and messages it
  can read, plus Web Push for people not in the app. A per-request NDJSON
  stream carries Piglet's own streaming reply.
- One Piglet turn at a time per thread. A second @mention queues behind it.

## Decisions (2026-10-12)

| Question | Decision |
|---|---|
| Provider | Plaid only, for institution coverage. Tier 2 means bringing your own Plaid keys. |
| Conversation structure | No single shared thread. A log (Piglet's summaries and alerts, plus thread cards) is home, with any number of shared or private topic threads. |
| When Piglet replies in a shared thread | A mention always gets a reply; otherwise the reply classifier decides (see "Group chat behaviour"). |
| Default visibility of newly linked accounts | `shared`. The Link success screen asks "Share with the space?" with Yes preselected, so making an account private is one tap at link time. |
| Budget style | Piggy banks: monthly amounts fed by categories, with leftover rules and one-month moves (decided 2026-10-13). |
| Hosting | One small VM of its own. |
| Household vs. space (2026-10-13) | "Space". A person can be in several. No automatic personal space. Accounts never move between spaces. Private accounts and private chats stay inside each space. |

## Proactive behaviour

**v1 (fixed jobs):** a `proactive.py` ticker, at-most-once
per job per period, writing a log entry and then sending a push:

- Weekly space summary (Sunday evening) → log.
- Budget threshold alerts (a category passes 80% / 100%) → log.
- New or changed recurring charge (a new subscription, a price increase) → space
  log, or the owner's private log entries if the account is private.
- Large or unusual transaction (configurable threshold) → same routing rule.
- Reconnect nudge when a Plaid Item needs re-auth → the owner's private log entries.

Each job's data scope is the audience of the entry it writes, so a log entry
can never mention a private account. Discussing an alert happens in a thread opened
from it, so the log stays a readable timeline.

**Future spike: agent-authored schedules and triggers.** Let Piglet create its own
proactive work from conversation ("check in on dining every Friday", "tell us when the
Japan fund reaches $5k"). Sketch to explore:

```
automation
  id, space_id, audience (shared | private), audience_user_id
    (results post to the log for this audience; this fixes the scope),
  created_by_user_id, created_via_message_id,
  trigger_kind (schedule | event),
  schedule (RRULE in the space timezone)  or
  event (transaction_added | balance_changed | budget_threshold | recurring_changed, with a filter),
  instruction (natural-language prompt for the agent turn),
  status (proposed | active | paused), last_fired_at, fire_count
```

Questions for the spike: proposals versus direct creation (lean: Piglet proposes and a
human taps Enable), limits (number of automations per space, fires per day, token
budget), how events from the Plaid sync stream are matched against filters cheaply
without a model call, and whether claude.ai's own scheduled tasks or routines could
replace part of this for the MCP side. The fixed v1 jobs should be built as rows in this
table where possible, so the spike extends them instead of replacing them.

## Proposed: flexible piggy banks and a money plan (design, 2026-10-17; not built, except per-person views, goals from balances and goal pools)

Today every piggy bank is a monthly spending limit fed by categories. That fits a household
budget, but not a renovation with one budget for the whole project, a bill paid every six months,
paying down a card, or saving for a trip. Nor does anything tie the budget to the money actually
coming in. This section is the design for loosening that without making the numbers unreliable.

### Principles

- **Flexible configuration, structured storage.** People describe what they want ("we raised
  $180k for Maple St: $40k roof, $25k electrical, until we sell"; "pay off the Visa by June and
  save $3k for next summer"), and Piglet turns it into a proposal built from a fixed set of
  building blocks, which a member accepts (`proposals.py`, server-written summary). The model
  never computes or stores a number anyone sees: every figure comes from the database the same
  way every time, so alerts, recaps, the pigs and the visibility rules work for any combination.
- **Today's piggy banks are one combination of the blocks**: spend, monthly, fed by categories.
  Nothing changes for a space that doesn't ask for more.
- **Piglet still never moves money.** Where money should go is a plan; Piglet checks the plan
  against what the accounts actually did and says when they disagree.
- **Visibility doesn't loosen.** See "Visibility" below.

### Building blocks

Every piggy bank (spending line, goal or project budget) is a combination of:

| Block | Options | Today |
|---|---|---|
| **Kind** | `spend` (a limit that spending drains), `save` (a goal money goes into), `pay_down` (a balance to bring to a target, usually 0) | `spend` only |
| **Period** | `month`, `week`, `quarter`, `year`, `every_n_months` (a six-month bill), `range` (start date, optional end: a project), `none` (one running total) | `month` |
| **Amount** | per period (`spend`), a total for the range (`spend` + `range`), or a target with an optional date (`save`, `pay_down`). Still versioned by `effective_from`, so past periods add up as they did | per month |
| **Fed by** | categories, specific accounts, matching rules (merchant, description, amount: "Zelle to J. Smith"), or someone sorting a transaction into it ("Which piggy bank?") | categories, plus sorting for shared categories |
| **Measured by** | spending that feeds it (`spend`); an account's balance (`save` with its own account); a share of an account (`save` sharing an account: "Shares" below); balance paid down (`pay_down`) | spending |
| **At the end of a period** | `reset`, `rollover`, `put_toward` another piggy bank (now including a goal); for a `range`, a final recap | reset, rollover, put_toward (text) |
| **Alerts** | thresholds (80%, 100% by default; none allowed); for goals, "behind pace" | 80%, 100% |

Examples of what the blocks express:

- Groceries: `spend`, `month`, $750, fed by Groceries.
- Car insurance: `spend`, `every_n_months` = 6, $540, fed by the insurer's recurring series.
- Maple St roof: `spend`, `range` 2026-11-01 to (open), total $40,000, fed by Roofing + rule
  "Zelle to Peak Roofing".
- Vacation: `save`, target $3,000 by 2027-06-01, measured by a share of the savings account.
- Visa payoff: `pay_down`, target $0 by 2027-06-01, measured on the Visa's balance.

### Two ways a space can budget

`spaces.budget_mode`:

- **`limits`** (the default, and today's behaviour): spending lines have amounts, and nothing
  tracks where the money comes from. Goals still work, measured from balances.
- **`funded`**: every dollar that comes in is given a job. Piggy banks hold real money from the
  plan, and the plan reconciles against the accounts. For people who want "rooted in my actual
  bank account".

### The funded plan

Money in is non-transfer inflows to budgeted accounts (shared, `include_in_budget`, cash-type:
checking and savings), mostly income-group categories; a detected paycheck series helps but
isn't required. Each period it is assigned in order:

1. **Bills**: active recurring series due before the next expected income are set aside.
2. **Spending lines**: each `spend` piggy bank gets its amount for the period, in `position`
   order.
3. **Goals**: what's left is split across `save` and `pay_down` piggy banks by **weights** (60%
   Visa, 40% vacation) or fixed amounts per period ($200 a month to vacation), or a mix (fixed
   first, then weights).
4. **Unassigned**: anything left is free money: "safe to spend", or ready to be given a job.

- **Short months.** If $4,800 came in against a $5,200 plan, Piglet says so plainly. Bills and
  spending lines are funded first and goals get less, unless the space has set a different order.
- **Leftovers** follow each piggy bank's end-of-period rule; `put_toward` a goal means money
  left in Eating out tops up the vacation automatically.
- **Plan notes.** When income lands, Piglet posts a server-written log note: "Paycheck in:
  $2,000. Plan: $1,200 to the Visa, $800 to vacation savings." It then watches for the matching
  card payment and transfer to savings (transfer pairing) and ticks each line off. A move it
  can't see (to a bank that isn't connected) can be marked done by hand.

### Reconciliation

In `funded` mode this always holds, for the space's budgeted cash accounts:

```
cash in budgeted accounts = what's left in spending lines
                          + what goals hold in those accounts
                          + the card-payment reserve (below)
                          + unassigned
```

When it doesn't (an unexpected charge, a transfer the plan doesn't know about, a balance that
moved without a transaction), Piglet points at the gap and asks: "$212 isn't accounted for.
Was this from Groceries?" It never quietly adjusts a number to make it fit.

### Credit cards

- **Card spending** drains spending lines the moment it happens, like any purchase. The same
  amount moves into a **card-payment reserve**, because the cash leaves later, when the card is
  paid.
- **A card payment** (a paired transfer from checking) first covers that reserve. Only the part
  above it pays down old balance, and only that part counts as progress on a `pay_down` goal.
  Without this, paying for this month's groceries would look like progress on the payoff.
- **Projections.** `liabilities` already has the card's APR, minimum payment and statement
  balance, so a `pay_down` goal can say what's needed per month to hit the date, the payoff date
  at the current pace, and the interest saved by paying more.

### Goals measured from balances

- **A goal with its own account** (a dedicated savings account) is measured by that account's
  balance, from `balance_snapshots` (one per account per day already).
- **`pay_down`** is measured by the liability account's balance, adjusted as above. Built for
  cards without the reserve (2026-10-19): a card's goal is a payoff plan, see "Goals from
  balances (built)".
- Balances are only as fresh as the last sync (Plaid updates each bank 1–4 times a day), and the
  pig says when it was last updated.

### Shares (several goals in one account)

Built in a simplified form on 2026-10-19 as **goal pools** (see "Goal pools (built)" below): goals
hold set-asides from a pool of accounts rather than shares of one account, and there's no "Which
goal did this come from?" question; a pool that falls short is flagged and Piglet offers to rebalance.

- When goals share an account, each holds a **share** of its balance, recorded as events
  (contribution, withdrawal, move) so the history adds up. Shares can never add up to more than
  the account's balance; if the balance falls below them, Piglet flags it rather than shrinking
  a goal on its own.
- **Money leaving** a shared account is asked about ("Which goal did this come from?"), the same
  way "Which piggy bank?" works today, and sticky the same way.

### Projects (a `range` period)

For the real-estate case: a space per project, linked to that project's own account; the people
who raised the money are its members.

- Piggy banks run over the project's dates with totals per line (Roof, Electrical, Permits,
  Holding costs), with a burn view ("$41k of $60k, six weeks in") and a project recap at the end.
- **Contractor payments** show up as "Check 1043" or "Zelle to J. Smith", so they're fed by
  rules ("Zelle to J. Smith is Electrical"), which Piglet proposes after someone sorts one by hand.
- **Costs that never touch a connected account** (closing costs at the title company, the
  purchase itself, cash) need manual entries. See open questions.

### Visibility

- **Spending lines and funded-mode totals** count only shared, `include_in_budget` accounts,
  as piggy banks do today, so everyone in the space sees the same numbers.
- **A goal tied to a private account** (paying down my own card) is private to that account's
  owner: it gets an audience like threads and log entries, and its notes, alerts and plan lines
  go only to that audience. This is new for piggy banks and needs cases in
  `tests/test_visibility.py` before it ships.
- Shares, plan notes and reconciliation questions are about the accounts they name, so their
  audience is those accounts' audience.

### Agent

`propose_piggy_banks` (and a new `propose_plan` for `funded` mode: order, weights, fixed
amounts) gain the new blocks. Piglet maps what people say onto them and asks when something is
ambiguous ("Should the roof budget reset each month, or is it one total for the project?"). The
server validates the combination when proposed and again when applied (`clean`), and writes the
summary the card shows. Read tools report goal progress, projections, the plan and safe to spend
from the database.

### Data model sketch

```
spaces.budget_mode              limits | funded
piggy_banks                     + kind (spend | save | pay_down), audience (as threads)
piggy_bank_amounts (versions)   + period, every_n, range_start, range_end, target_minor,
                                  target_date, measure (spending | balance | share | paid_down),
                                  account_id, weight, fixed_minor, rule_ids
piggy_bank_rules                piggy_bank_id, match (merchant | description | amount range | account)
piggy_bank_shares               piggy_bank_id, account_id, kind (contribution | withdrawal | move),
                                  amount_minor, transaction_id, at
plan_runs                       space_id, period, inflow transaction ids, assigned json, created_at
plan_lines                      plan_run_id, piggy_bank_id, amount_minor, matched_transaction_id,
                                  done_at, done_by
manual_entries (open question)  space_id, date, amount_minor, description, category_id, created_by
```

The unused `goals` table folds into piggy banks (`save` and `pay_down`) and is dropped.
`piggy_banks.py` moves from months to periods: a month is one kind of period, so `status`,
`detail`, `recap` and the alerts take a period instead of a 'YYYY-MM'.

### Worked examples

1. **This household (`limits`, unchanged):** Eating out, Shopping, Personal care: monthly
   spending lines fed by categories. Nothing changes unless the space asks.
2. **Card payoff plus vacation (`funded`):** paychecks into checking. The plan funds bills, then
   Groceries $750 and Eating out $400, then splits the rest 60/40 between "Visa to $0 by June"
   (`pay_down`) and "Vacation $3,000 by June" (`save`, a share of savings). Each paycheck posts
   a plan note, the card payment and savings transfer tick it off, and the Visa pig shows its
   payoff date at the current pace and the interest saved.
3. **Maple St rehab (`limits`, range):** a space for the project's account with the two
   partners. Roof $40k, Electrical $25k, Permits $3k, Holding costs $6k, from 2026-11-01. Checks
   and Zelle payments are sorted once and then fed by rules. A project recap closes it out.
4. **Car insurance every six months:** `spend`, `every_n_months` = 6, $540, fed by the
   insurer's series. In `funded` mode it's funded $90 a month, so the bill is covered when it
   comes.

### Open questions

- **Manual entries** for costs that never touch a connected account (purchase price, closing
  costs, cash): needed for projects. How they show and who can add them.
- **Project income and profit**: sale proceeds or rent minus all-in cost at the end, or only
  spending against the budget?
- **Custom categories**: projects want their own (Roofing, Permits); categories are per space
  already, but there's no way to add one yet except through proposals.
- **Weights versus fixed amounts**: which is easier for people to reason about, and which
  should Piglet default to?
- **Pending transactions** in `funded` mode: drain spending lines at pending (more accurate) or
  at posting (simpler)?
- **Moving a space from `limits` to `funded`**: start from the current balances as unassigned
  and let people assign them, or start fresh from the next income?

### Build order

1. **Periods** (week, quarter, year, every_n_months, range, none) for spending lines, plus
   rules as a feed: covers projects and odd-period bills. `piggy_banks.py` moves to periods.
2. **Goals from balances** (built 2026-10-19; see "Goals from balances (built)" below): `save`
   with its own account and `pay_down` with projections, and per-goal audiences with their
   visibility tests.
3. **Shares** for goals sharing an account, with "Which goal did this come from?". Built in a
   simplified form as goal pools (2026-10-19), without the question.
4. **`funded` mode**: the plan, plan notes, reconciliation, the card-payment reserve and safe to
   spend.
5. **Manual entries** and project recaps, once the open questions are settled.

### Goals from balances (built 2026-10-19)

Step 2 of the build order (`goals.py`, migration 0021, `tests/test_goals.py`, goal cases in
`tests/test_visibility.py`). Not in it: shares of one account across goals (step 3), funded mode
and the card-payment reserve (step 4), other spending periods (step 1).

- **Storage.** A goal is a `piggy_banks` row with `kind` `save` or `pay_down` (every earlier row is
  `spend`), plus `account_id`, `start_balance_minor`, `start_date`, `count_existing` and
  `audience_user_id` (NULL = the space's; a user id = private to them). The target and date are
  `piggy_bank_amounts.target_minor` / `target_date`, versioned by `effective_from` like amounts, so
  a change applies from this month on. The unused `goals` table from 0001 is dropped. Names are
  unique per audience (the space's piggy banks and goals share one namespace; a private goal's
  name never clashes with, or reveals itself to, anyone else). One goal per account until shares.
- **Kept out of the budget.** Everything in `piggy_banks.py` reads only `kind = 'spend'`: a goal is
  never in a month's status, sorting or "Which piggy bank?", moves, leftovers, the 20-piggy-bank
  cap, view proposals or the monthly recap (which doesn't mention goals yet). Budget alerts stay
  monthly and about spending.
- **The math** (integer minor units; ratios are exact fractions):
  - *save*: progress = balance − start, or the whole balance when `count_existing` (Piglet asks
    whether to count money already there before proposing; the server refuses a proposal on an
    account holding money until it's answered). Total = the target. Shown capped at the target.
  - *pay_down*: progress = owed at start − owed now, total = start − target (target defaults to
    $0). The pig's fill = paid ÷ total, clamped to 0–1: it fills up as the debt falls. *Owed* is:
    - a **loan** (mortgage, student, other): its balance (Plaid reports what's owed as positive).
      Nothing new goes on a loan; if it grows anyway the goal says so in a server-written note
      ("$120 more on the loan than paid this month").
    - a **credit card**: a **payoff plan** (2026-10-19, replacing the carried-balance measure built
      earlier that day). A card that's still used doesn't go down by one number: payments take it
      down while new charges and interest put it back up. Measuring only what's carried from the
      last statement understated the debt (a card carrying a balance has no grace period, so new
      purchases cost interest right away) and made the goal jump up on every statement date. So:
      - **What's owed now** is the card's balance, new purchases included, and progress counts
        from the **statement before the goal began** (`start_balance_minor`/`start_date` are that
        statement's; a goal made before statements came through finds it when evaluated), so the
        payments since that statement count. Progress is the net: payments − new charges − interest.
      - **Paid off** when nothing is carried from its statements: the latest statement's balance
        minus the payments and credits posted since (`coalesce(posted_date, date)`); the statement
        after one paid in full is in its grace period until its due date (the one reported, else 25
        days). So paying each statement in full keeps it paid off, with this month's purchases on it.
      - A **monthly amount**, the plan (`piggy_bank_amounts.amount_minor`, versioned by
        `effective_from` like a piggy bank's amount; 0 is none; `propose_goal`'s `monthly_amount`):
        how far to bring it down each month, **net**: payments minus new charges and interest. An
        earlier version planned a monthly *payment* and added the card's typical charges and
        projected interest to it; that double-counted interest a piggy bank already paid and
        assumed the piggy banks covered what went on the card, when bills paid from checking
        (mortgage, auto) take much of the budget. Netting needs no such assumption, counts interest
        once, and shows spending that outruns the payments.
      - Measured over the **statement cycle** (since the latest statement; without one, the calendar
        month), whatever the lens. The tile says "Down $2,133" (or "Up $893") "of $3,400 · $30,000
        owed"; the sheet shows the cycle's payments, new charges and interest, the card's typical
        new charges (the last 90 days of purchases, a month's worth, interest aside) for comparison,
        and "Pay $1,267 more by Nov 7 to be down $3,400, plus whatever else goes on the card". With
        a date and no amount, it asks what the date takes (what's owed ÷ months left).
      - **Cumulative, not month by month** (2026-10-19): with an amount, the tile and sheet compare
        the drop since the plan began with what it expects by the end of the cycle under way (each
        cycle's amount, as versioned), "Down $6,100 of $8,000 · $24,000 owed", so commissions and
        bonuses carry lean months. Behind only on finished cycles, by more than a quarter of a
        month's amount; the statement note says how it stands so far.
      - The **payoff estimate**: what's owed ÷ the monthly amount, labelled an estimate.
      - **Several cards, one plan** (2026-10-19, migration 0026 `goal_accounts`): "put $4,000 a month
        across our three cards" is one goal. Its cards must share an audience (all shared, or all
        one person's private cards); it's shown only where all are in scope, becomes the owner's
        if one is made private, and is deleted when any is disconnected. It adds the cards up,
        counts from their statements, tracks by calendar month (their cycles differ), lists each
        card with its rate and due date, and says extra goes to the highest APR first (avalanche;
        advice only, Piglet never moves money). Each card's statement gets its own note.
      - **A new statement** gets a log note for the goal's audience within 5 days of its date
        (`goal_statement`, once): "New Visa ••1234 statement for **Visa payoff**: $4,041, due Nov
        22. Since the Sep 28 statement you paid $550, $1,225 of new charges went on the card and
        interest added $41, so it's $741 higher."
      - Statements come from `/liabilities/get` (`last_statement_balance`,
        `last_statement_issue_date`): each sync keeps the latest in `liabilities.last_statement_date`
        and a history row in `card_statements` (migration 0023). No statement in the last 45 days
        (sandbox, or a bank linked before card details were asked for: Settings offers "Add card
        details", Link's update mode with `additional_consented_products`): it counts from its
        balance when it began and says so (`measure_note`).
    - The API returns `measured_by` (`set_aside` | `balance`), `measured_minor`, `balance_minor`,
      the card's `statement` (date, balance, due date, paid since, in grace, carried) and `plan`.
  - Balances come from `balance_snapshots` (the latest per account; the sheet shows its date,
    "Balance updated Oct 18", and the API also returns the connection's last sync).
  - *Needed* with a date: remaining ÷ days from today through the date, × 365.25/12 a month, × 7 a
    week, × the pay period's length a paycheck; rounded up, never more than what's left.
  - *Lens windows*: a goal uses the person's lens (the Week/Month switch, or their default with
    Mine) over its own window, not clipped to the month (a week is Monday–Sunday, a pay period
    payday to payday). The window asks for remaining-at-its-start × its days up to the date ÷ days
    from its start through the date (all of it once the window reaches the date); what went in
    (or was paid) since the window began counts against that, so `left` = share − done. A card's
    plan asks for its monthly payment by calendar month instead. Without a
    date, the tile shows progress only. Per-goal lenses aren't settable yet (`propose_my_view`
    takes spending piggy banks only).
  - *Pace*: a straight line from where it started to the target on the date; behind when progress
    trails it by more than 2% of the total.
  - *Projections*: the recent pace is the net change between the oldest and newest snapshots in
    the last 90 days (at least 14 days apart), with the date it
    reaches the target at that pace. For a card or loan with terms (`liabilities`), the monthly
    payment that clears what's owed by the date with interest (a card: plus its typical new
    charges), and for a loan the interest at that payment versus paying only today's minimum (or
    that the minimum never pays it off): simple monthly compounding at APR/12, labelled estimates.
- **Funding order** (2026-10-19, migration 0025: `piggy_banks.funding_order`). People want to pay a
  card off before saving, so goals can be put in order with `propose_funding_order` (the space's
  goals, or one person's own private goals: separate orders, never mixed). A goal waits while an
  earlier one in its order isn't reached: its tile says "Waiting · after Chase payoff", the sheet
  says when that's expected, and it asks for nothing, has no pace and gets no behind-pace alert.
  Setting money aside for it still works. Piglet sizes monthly amounts first to last. When a goal
  is reached its note names the next one and suggests moving its monthly amount there (Piglet
  proposes it; a member accepts).
- **Visibility.** A goal on a shared account is the space's; a goal on a private account is private
  to its owner and can only be proposed in their private conversation (a shared conversation's
  scope doesn't contain the account, and the tool says so plainly). A goal is shown to an audience
  only when its account is in that audience's `Scope` and its own audience includes them
  (`goals.visible_sql`), evaluated on every read, so **a goal follows its account**: making the
  account private hides a space goal from everyone but the account's owner (and shows it again
  when shared), while sharing the account never widens a private goal. Alerts and accepted notes
  go to `goals.audience_of` (its own person when private, else the account's audience; nobody
  when the account is hidden). Home's `GET /piggy-banks` merges the space's piggy banks with the
  goals the session user sees; `PUT /piggy-banks/order` accepts only those; another person's
  private goal is a 404 in the sheet and a 400 in the order, never named in a clash message.
- **Proposals.** `propose_goal` (create, or change name/target/date) and `propose_remove_goal`,
  kinds `goal` and `remove_goal`. The summary is server-written ("Save $3,000 for Lisbon trip by
  Jun 1, 2027 in Savings ••5678, counting from today's $500: about $392 a month." / "Pay Visa ••1234
  down to $0 by Jun 1, 2027: about $410 a month at 22.9% APR (Visa payoff, from $4,000 owed when it
  starts).", plus "Only you will see it." for a private one). The starting balance is the one the
  proposal recorded, so what was accepted is what's stored. `goals.clean` runs again under the
  thread's scope when it's accepted (the account still visible there, a private one still the
  owner's conversation, the date still ahead). Read tool: `goals`.
- **Alerts** (`proactive.goal_alerts`, at most once via `alerts_sent`): reached (once per target),
  and, calmly, behind pace at most once a month, from the 10th, for a goal with a date that began
  at least 30 days ago.
- **Disconnecting or leaving.** A goal goes with its account: disconnecting the bank (or its owner
  leaving, or deleting their account) deletes its goals, their versions, everyone's order rows,
  alerts and accepted notes about them, and rewords proposals that named the account
  (`purge.delete_connections`, `goals.delete`).
- **The app.** Goal tiles sit in the same grid and reorder like any pig, with a small flag (and a
  lock when only you see it). The pig fills as it's saved or paid down; the tile says what the
  lens asks for ("$44 this week", or "On track") over the progress line ("$1,574 of $3,000",
  "$3,349 of $4,636 paid"), with the same level and counting animations. The goal sheet
  (`GoalSheet.tsx`) has progress, the account and when it was updated, this window's line, the
  needed amounts, projections and a balance sparkline since it began.
- **Demo.** "Lisbon trip" (save, the shared savings account, $3,000 eight months out) and "Pay off
  the Visa" (the visitor's card, with card terms), both begun 90 days ago over a daily balance
  history worked back from today's balances through the transactions; the Visa gets extra
  payments twice a month so it's ahead of pace on any day.

### Goal pools (built 2026-10-19)

Step 3 in a simpler form (`goals.py`, `adjustments.py`, migration 0022, `tests/test_goal_pools.py`,
pool cases in `tests/test_visibility.py`). Not in it: "Which goal did this come from?", funded mode.

- **Pools, not shares of one account.** A savings goal draws on a pool by default (`account_id`
  NULL): it holds money *set aside* from the pool's combined balance, and no money moves. The space's
  pool is its shared, `include_in_budget`, visible checking and savings accounts; a private goal's
  pool is its owner's own private checking and savings (never mixed with shared ones, never anyone
  else's). Balances are each account's latest snapshot, in the space's currency. The one-account
  savings goal stays as an option for people with a dedicated account (Piglet asks first); pay-down
  goals are unchanged.
- **Events.** What a goal holds is the sum of its `goal_events` (`set_aside`, `take_back`, `move_in` /
  `move_out` in pairs, `leftover`, `adjust`), each with a signed amount, who did it (a user id,
  `proposal:<id>` or `leftover:<piggy bank id>`) and the day, so its history adds up and its chart is
  the running total by day.
- **The math.** Free = pool balance − everything its (active) goals hold. A set-aside, by anyone or
  any proposal, can only use free money; a take-back never more than the goal holds. When spending
  later drops the pool below its set-asides, nothing shrinks: each goal is *covered* in proportion
  (held × balance ÷ total held, rounded down), and the pool reports its shortfall. A goal's progress,
  pace, lens window and projections work as for account goals, over what it holds.
- **People act directly.** In the goal sheet, "+ Set aside" and "Take back" open an amount field;
  `POST /piggy-banks/{id}/set-aside` checks it (a member for the space's goal, only the owner for a
  private one; the person's own scope, so someone else's private goal is a 404), writes the event and
  an audit row. No step-up.
- **Piglet proposes, a person accepts.** `propose_adjustments` is one card with a list of changes
  (set aside, take back, move between goals on the same pool, a goal's target or date, a spending
  piggy bank's monthly amount). It's validated as a whole for the thread's scope (free money after
  all the changes; a private goal only in its owner's private conversation; never mixing private and
  shared things), the summary lists each change in plain words from the database, and accepting
  applies it atomically after validating it again. The model never writes a set-aside itself and
  never says money moved. When a pool is short, home shows one quiet line ("You've set aside $4,000
  but $3,200 is in your accounts"; a private pool's only to its owner), which opens a draft to
  Piglet, "Help me rebalance my goals", not sent; Piglet works out a plan (proportional take-backs,
  or asks which goal matters most) and proposes it in one card.
- **Leftovers.** A spending piggy bank's `put_toward` can name one of the space's pool goals
  (`piggy_bank_amounts.leftover_goal_id`). On the recap's schedule the month's leftover is set aside
  for it, capped by free money, at most once per piggy bank and month (`alerts_sent`), with a calm
  note in the log for the space (no push); the recap leaves it to that note.
- **Purging.** Disconnecting accounts in a pool leaves its goals (the pool may become short); a goal
  measured on a disconnected account is deleted as before. Leaving a space deletes your private
  goals and their events; your set-asides for the space's goals stay. Deleting the space deletes all.
- **Demo.** "Lisbon trip" is a pool goal with six set-asides by the two of them over ~90 days
  ($1,240 of $3,000, ahead of pace); "Pay off the Visa" is unchanged.

### Views: week, month and pay period, per person (built 2026-10-19)

The budget stays shared and is configured by proposals as before. How each person *views* it is
personal: Alex can see Groceries by week while Sam sees it by month, and nothing changes for Sam
(`piggy_views.py`, `tests/test_piggy_views.py`).

- **Lenses**, per piggy bank and per person: `month` (the default, and how it always worked),
  `week` (this week's share of what's left) and `pay_period` (from one payday to the next, by that
  person's pay schedule). A per-person default covers piggy banks without their own lens.
- **The math**, for today's monthly spending piggy banks (any other month shows by month):
  - *today* is the date in the space's time zone. The **window** is the current week, Monday to
    Sunday, or the current pay period (from the last payday on or before today to the day before
    the next), clipped to the month. A week from Mon Sep 28 to Sun Oct 4 is Sep 28-30 in
    September and Oct 1-4 in October.
  - *available* is the month's amount plus moves plus what rolled over, as in `status`.
    *before* is what the piggy bank counted from the 1st to the day before the window and
    *through* from the 1st to the window's last day, each floored at zero the way the month's
    spending is (refunds refill, never past full), by the same rules as `status`: sorting,
    left-out purchases, refunds, and the categories it had that month
    (`piggy_banks.spent_between`). Spent in the window = *through* - *before*.
  - **Share** = max(0, *available* - *before*) × (days of the window in this month) ÷ (days left
    in the month from the window's start), rounded down to a minor unit. **Left** = share - spent
    in the window, negative when over.
  - It always adds up to the real monthly budget: the last window of the month has all the days
    left, so its share is everything that's left, and spending exactly each window's share uses
    exactly the month's amount. Spending less leaves more for later windows; overspending before
    a window (or having nothing left) gives it a share of zero, so anything spent in it shows as
    over. A move counts for the whole month, so it changes the share from the window it's made in
    on. Piggy banks start and stop by month, so one that starts this month has its whole amount
    from the 1st, and one removed from next month is still here this month.
- **Pay schedule**, per person (paydays don't depend on the space): `weekly` or `biweekly` from an
  anchor payday, `semimonthly` (the anchor's day of the month and a second day) or `monthly` (the
  anchor's day); a day past the end of a short month means its last day. Weekend and holiday
  shifts aren't modelled. Piglet can suggest one from regular deposits in income categories on
  the accounts the conversation can see (`detect_paydays`: at least three in four months, on a
  weekly, every-other-week, twice-a-month or monthly pattern), but the person confirms it.
- **Storage** (migration 0019): `piggy_bank_views (space_id, user_id, piggy_bank_id, lens)` with
  `piggy_bank_id = ''` for the person's default (no id: the primary key is the triple), and
  `pay_schedules (user_id, cadence, anchor, second_day)`. Leaving a space deletes that person's
  views there; deleting an account deletes both (`purge.py`).
- **Changing them**: only by accepting Piglet's proposal. `my_view` (a read tool) returns the
  requester's views, pay schedule, this week's and pay period's dates and any detected paydays;
  `propose_my_view` proposes a default and/or lenses per piggy bank and/or a pay schedule.
  The proposal belongs to the turn's requester (`proposals.owner_user_id`): only they can accept
  or decline it, in any thread (403 for anyone else; others see the card with a note and no
  buttons), it counts in nobody else's attention line, and accepting it posts no log note. Its
  summary is server-written ("Your view: Groceries, Eating out by week; everything else by month.
  Pay schedule: every other Friday from Oct 23."). The tools refuse in a log turn (there's no
  requester) and when the requester isn't in the conversation's audience. In a shared
  conversation, the reply about someone's view is visible to everyone in it, like anything else
  said there; the pay schedule is a personal setting rather than account data, and paydays are
  only detected on accounts that audience can see.
- **The app**: `GET /piggy-banks?view=month|week|mine` (and the same on `/piggy-banks/{id}`).
  Rows with a week or pay period lens get a `view` (window, share, spent, left); the result says
  whether the person has saved views and which lens is showing (one, or `mixed`). Home has a quiet
  switch by the month line, "Week | Month" with no saved views and "Mine | Month" with some,
  remembered per device. The line follows the lens ("This week · 4 days left", "This pay period ·
  until Fri Oct 23", "October · 12 days to go"); when lenses are mixed each tile says its own
  ("this week", "this paycheck"). Tiles show what's left for their lens and drain by its share;
  the pig sheet adds "This week: $60 of $165 spent" above the month's numbers.
- **Alerts stay monthly** (80%/100% of the month's budget), whatever anyone's view.
- **Order, per person** (built 2026-10-19, migration 0020): long-press a pig on home to pick it up,
  drag it to a new spot, release to drop (`hooks/useGridReorder.ts`; Alt + arrow keys on a focused
  tile does the same). It changes only your home:
  `piggy_bank_order (space_id, user_id, piggy_bank_id, position)`, saved by
  `PUT /piggy-banks/order {ids}` (the space's piggy banks that exist this month, each once; anything
  else is a 400) and applied by `GET /piggy-banks` (`piggy_views.in_order`). **The rule**: the
  piggy banks you've placed come first, in your order; any you haven't (new since you last
  arranged them, or all of them if you never have) follow in the space's order
  (`piggy_banks.position`, which proposals change and which Piglet's lists and everyone else's
  home use). A removed one simply drops out. Saving places exactly the ids sent. Leaving the space
  or deleting your account deletes your order there (`purge.py`).

**Later**, as periods arrive (build order above), lenses extend the same way: a lens is a window
plus a share rule over a piggy bank's own period. A `save` goal in a pay-period view shows what to
put in this paycheck (what's still needed ÷ paychecks left before its date); a `pay_down` goal
the same for the payment. A `range` project gets its own native views (this week's burn against
the remaining total ÷ weeks left, or by phase) rather than calendar months, and a quarterly or
every-six-months bill can be viewed per month or per paycheck as what to set aside. The rule that
makes it safe stays: a view never changes the shared numbers, alerts or anyone else's screen.

## Milestones

1. **Data layer and Plaid sync** (built 2026-10-12). Schema with all v1 tables, spaces,
   invites, visibility scopes, the Plaid client (link token, exchange, `/transactions/sync`
   with pagination restarts, remove), the sync engine (sticky edits, pending→posted, transfer
   pairing), read queries, budgets and rules, the `piglet-admin` CLI, and tests.
2. **Server and webhooks** (built 2026-10-12). `piglet-server` (Starlette): the Plaid
   webhook endpoint (ES256 JWT verification with rate-limited key fetches;
   `SYNC_UPDATES_AVAILABLE` queues a sync, and ITEM codes set connection status), one sync
   worker thread with deduplicated requests and a safety-net poll, Google sign-in with invites as the allowlist and sessions in SQLite, and the app API (me, link
   token, exchange, reconnect via update mode, sync now, disconnect, account settings,
   invites). Verified against the sandbox, including real signed Plaid webhooks arriving
   through a Cloudflare tunnel (`SYNC_UPDATES_AVAILABLE` → verified → sync run).
3. **Agent and conversation** (built 2026-10-12). The conversation store (`conversation.py`:
   log, threads, messages and memory, all audience-checked), agent tools bound to a turn's
   `Scope` (`agent_tools.py`), proposals for space writes (`proposals.py`, accepted by any
   member who can read the thread), the agent loop (`agent.py`), the reply
   classifier (`classifier.py`), the turn runner and live-updates hub (`chat.py`), and the
   conversation API including SSE (`chat_routes.py`). Models: `claude-opus-5-5` for both agent
   and classifier by default (configurable), with server-side refusal fallbacks. Tested with a
   scripted model. Running against the real Claude API in production since 2026-10-13.
4. **Frontend** (built 2026-10-12). `web/`: the log is home, with
   a pinned budget card, Piglet's entries with "Ask about this", and conversation cards. Typing
   there starts a shared or private conversation. Conversations show speakers by name, tool
   cards, proposal cards (accept/decline, updated live) and "Piglet, jump in". Settings covers
   members, invites, banks (connect via Plaid Link, reconnect, sync, disconnect), per-account
   sharing, budget inclusion, hiding, and memory. Live updates arrive over SSE. Served by the
   server with a CSP that allows only Plaid Link's script, iframe and API hosts.
   Tested on 2026-10-13 from the installed iOS app: Plaid Link with a password bank and an OAuth
   bank, the first sync, and the share step.
   Redesigned 2026-10-19 after a user found it overwhelming: home is now the piggy banks alone (a
   grid, the "to sort" and Subscriptions & bills rows, and a one-line "N things need you / N new
   updates" over the composer); the log comes in when you focus the composer or tap that line.
4.5. **Spaces** (built 2026-10-13). Rename household → space in schema, code, API and UI (a squashed initial
   migration, since nothing is deployed). Multiple spaces per user, the switcher, first-run
   setup, invites that need accepting, the operator allowlist, and Space settings (members,
   invites, roles, leave, remove, delete), with tests that one space never sees another.
5. **Deploy** (done 2026-10-13): its own e2-micro, with `infra/` and
   `deploy.sh` (Caddy + Cloudflare Origin cert, IAP-only SSH, per-secret Secret Manager
   bindings, daily disk snapshots). **Proactive v1** (built 2026-10-13): Web Push, the weekly
   summary (a read-only agent log turn, Sunday 18:00 space time), budget 80%/100% alerts,
   large-charge alerts (owner-set threshold, default $500, off allowed) and reconnect nudges,
   at most once each via `alerts_sent`. **Recurring charges** (built 2026-10-13): detected
   from each account's history in every sync (`recurring.py`: weekly, every two weeks,
   monthly and yearly; fixed-price subscriptions and variable bills; split by amount when one
   merchant has several), a `recurring`/`show_recurring` tool and card, and alerts for a new
   series or a fixed price going up. Not yet: dismissing a series from the app (the
   `cancelled_by_user` status exists), and using Plaid's own recurring product. **Display cards** (built 2026-10-13): `show_transactions` (a
   table) and `show_spending` (bars per category, merchant, account, member or month) return
   their data to the model and a card the server builds, title included, so numbers on a card
   never come from model text. Not in log turns yet. **The MCP connector**: declined for now
   (2026-10-14). **Piggy banks** (built 2026-10-13/14) replace budgets; see the entities above.
   **2026-10-14**: invite emails (Resend), the app lock (Face ID on open and after a minute
   away), shared categories with "Which piggy bank?" questions and sorting any purchase into any
   piggy bank, piggy bank order, pushes for Piglet's replies and shared messages, deleting
   conversations, "Find the receipt in Gmail", and purchase dates by the day they were made.
6. **Automations** (prototype built 2026-10-14): Piglet proposes a scheduled log post, a member accepts,
   and it runs read-only for that conversation's audience (`automations.py`).
7. **Demo spaces and onboarding** (built 2026-10-17): open sign-in to a demo space of one's own
   with made-up data and a pretend partner (see "Demo spaces"; `demo.py`, `tests/test_demo.py`),
   the app's demo chip and sheets, first-run setup with the demo, passkeys only for people in a
   real space, and the "Getting started" sheet (see "Spaces"; `tests/test_getting_started.py`).
   Then the access list (`piglet-admin access`, the demo mode `open | list | off`;
   `tests/test_access.py`), and for people who join by invite a welcome note and "Earlier in …"
   in the log (`welcome.py`, `tests/test_welcome.py`).
8. **Per-person piggy bank views** (built 2026-10-19): week, month and pay period lenses, pay
   schedules and Piglet's `my_view` proposals (see "Views: week, month and pay period, per person"),
   and each person's own order of the piggy banks on home (long-press and drag; "Order, per person").
9. **Goals from balances** (built 2026-10-19): savings and pay-down goals as piggy banks of other
   kinds, with projections, per-goal audiences, alerts, goal tiles and sheet, and demo goals (see
   "Goals from balances (built)"). Then **goal pools** (built 2026-10-19): savings goals that set
   money aside from the shared (or a person's own) accounts, setting aside and taking back in the
   sheet, leftovers put toward a goal, and Piglet's `propose_adjustments` (see "Goal pools (built)").

10. **Attachments in conversations** (built 2026-10-19): photos, PDFs and CSV or text files in the
   composer and the history, a photo viewer, PDF thumbnails, and Piglet reading them (see
   "Conversation"; `attachments.py`, `tests/test_attachments.py`).

### Backlog (unordered)

- **Flexible piggy banks and a money plan**: designed, not built (see "Proposed: flexible piggy
  banks and a money plan"): other periods and project ranges, and a funded mode that splits
  income by weights. Per-person views (week and pay period lenses), goals from balances and goal
  pools (shares, simplified) are built.

- ~~Passkeys before sensitive actions~~: built 2026-10-13 (`passkeys.py`, SECURITY.md).
- ~~Privacy policy, consent and account deletion~~: built 2026-10-13 (`privacy.py`, `/app/privacy`,
  Settings → Delete my account). Disconnecting a bank now deletes its data instead of keeping history,
  along with the alerts about it and its rows in stored tables, charts and lookups (`purge._redact_copies`).
- **Bank refresh ("check now")** with Transactions Refresh ($0.12/successful call on Pay As You
  Go): rate-limited per connection, shown with who asked.
- **Duplicate accounts across logins**: on sync, flag an account matching an existing space
  account (institution, mask, type, `persistent_account_id`) and hide it pending confirmation.
- ~~Display cards in log turns~~: built 2026-10-14 (the weekly summary shows a spending chart).
- **Dismiss a recurring series** from the app (`cancelled_by_user`).
- ~~Piggy banks, part 2~~: built 2026-10-14 (the pig sheet, sorting and leaving purchases out).
- ~~Monthly recap~~: built 2026-10-14 (`piggy_banks.recap`, `proactive.monthly_recaps`, `RecapScreen.tsx`).
- ~~Invite emails~~: built 2026-10-14 (`mailer.py`, a Resend template).
- ~~Investments and Liabilities~~: built 2026-10-14 (Connect investments; holdings, card and loan terms, net worth). Banks linked before then need reconnecting for card and loan terms.
