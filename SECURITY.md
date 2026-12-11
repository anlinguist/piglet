# Security policy

Piglet reads people's bank data through Plaid, so it treats that data as the most sensitive
thing it holds. This document is the policy the project follows, and every rule in it maps
to code or infrastructure in this repository. A deployment is run by one **operator**, who
is responsible for information security, reviews this policy at each milestone and at least
quarterly, and updates it when the system changes.

## Data Piglet holds

- Account names, masks, balances and transactions from Plaid, and Plaid access tokens.
- People's names, email addresses and Google account ids (from Google sign-in).
- Conversations with Piglet, its memories, budgets, rules and alerts.
- Files people attach to messages (photos, PDFs, CSV and text files), encrypted on the server's disk.

Piglet never moves money, never holds bank credentials (Plaid Link collects those), and
never sells or shares data for advertising. The only third parties that process data are
the ones needed to run the app (see "Third parties").

## Access control

- **App users** sign in with Google (OAuth, verified email). Access is limited to the
  operator's access list (`ALLOWED_EMAILS`, and grants managed on the server with `piglet-admin
  access`, `access.py`), people already in a real space, and people with a live invite,
  rechecked on every request (`webauth.py`, `spaces.may_use_app`), so removing a grant signs
  that person out on their next request unless something else admits them. Demo spaces
  (`DEMO_ENABLED`) are `open` by default: anyone with a verified Google account may sign in,
  but only to a demo of their own: made-up data, no bank connections, no invites or member
  changes (`demo.py`, 403 `{"code": "demo"}`). With `list`, only the access list gets a demo;
  with `off`, nobody does. Creating a real space needs full access (`ALLOWED_EMAILS` or a
  `full` grant; `spaces.may_create_space`), except with demos off, when anyone who can sign in
  may. While the Google OAuth app is unpublished, Google also limits sign-in to its test users. A demo's pretend partner is a stand-in user that can never sign
  in: no Google account can be bound to it (a database trigger), sign-in refuses its reserved
  `.invalid` address, and it can never hold a session. Sessions are random tokens stored only
  as hashes, sent in `__Host-` cookies that are `Secure`, `HttpOnly` and `SameSite=Lax`, and
  expire 90 days after sign-in, however much they're used.
- **Multi-factor step-up with passkeys**: before anything sensitive (opening Plaid Link to
  connect or reconnect a bank, disconnecting a bank, inviting people, changing roles,
  removing someone, deleting a space other than a demo, removing a passkey), the person must pass a WebAuthn
  passkey check with user verification (Face ID, Touch ID, or a security key) in the same
  session within the last 5 minutes (`passkeys.py`). Passkeys are phishing-resistant: they
  are bound to Piglet's domain. Challenges are random, single-use and expire in 5 minutes;
  signature counters are checked. Adding another passkey or removing one needs a passkey
  check (or, to recover a lost passkey, a fresh Google sign-in), and removing one ends every
  session's confirmation. Removing the last one also signs out the person's other sessions. The step-up and the app lock apply to anyone in at least one real
  (non-demo) space; someone whose only space is a demo of made-up data isn't asked for a
  passkey, and joining or creating a real space turns both on for the whole session at once.
- **Inside the app**, visibility is enforced on the server: every read is limited to the
  accounts the conversation's audience may see, built from server state and never from user
  or model input (`scope.py`, `tests/test_visibility.py`). Spaces never see each other's
  data, and only the person who linked a bank can change or disconnect it.
- **Servers**: there is no public SSH. A firewall rule denies SSH and RDP from the internet
  (overriding the default network's open rules) and allows SSH only from Google
  Identity-Aware Proxy (`infra/setup.sh`). Administrative access is only through IAP with
  OS Login, which requires the operator's Google account; the operator keeps 2-step
  verification on that account. Project keys are blocked from instance metadata.
- **Least privilege**: the VM's service account has no project-wide roles; it can read only
  the specific secrets it needs. The app runs as an unprivileged system user under a
  hardened systemd unit (`infra/piglet.service`: no new privileges, read-only system, private
  /tmp and devices, kernel protections).
- **Access reviews**: quarterly, the operator reviews who can reach production (project IAM
  members, IAP and OS Login grants, the service account's secret grants) and who can use the
  app (`ALLOWED_EMAILS`, `piglet-admin access list`, space members, open invites, and the demo
  mode), and removes
  anything no longer needed.

## Encryption and secrets

- **In transit**: HTTPS only. Traffic passes through Cloudflare, which connects to the
  origin over TLS with an origin certificate; the firewall admits only Cloudflare's address
  ranges on port 443. Caddy sets HSTS, `X-Frame-Options: DENY` and `Referrer-Policy:
  no-referrer`, and the app sets a strict Content Security Policy. Calls to Plaid, Google
  and Anthropic are HTTPS.
- **At rest**: Plaid access tokens are additionally encrypted with Fernet
  (`crypto.CredentialBox`) and exist in plaintext only in memory. Attached files (and PDF
  thumbnails) are encrypted with the same key before they're written to disk beside the
  database (`attachments.py`). Disks and snapshots are encrypted by Google Cloud.
- **Secrets** (the Fernet key, Plaid secret, Google OAuth secret, Anthropic API key, Web Push
  key) live in Google Secret Manager with per-secret access grants. None are in the code,
  the repository, instance metadata or logs.

## Application security

- Every API route goes through one wrapper that checks the host, takes the user from the
  session only, requires same-origin JSON for changes, caps request bodies, and returns
  generic errors (`server.py`).
- Plaid webhooks are verified (signed JWT, key fetched from Plaid and kept, body hash, freshness)
  before they are trusted, and a webhook only ever triggers a pull from Plaid with the
  stored token (`webhooks.py`).
- The AI agent cannot change data: changes are proposals with server-written summaries that
  a person accepts. Text inside bank data and attached files is treated as data, never
  instructions.
- File uploads (`attachments.py`, `chat_routes.py`) take the same session, lock, membership and
  same-origin checks (as `application/octet-stream`), with a 10 MB cap, 4 files per message, a
  daily quota and a cap on unsent uploads. The type comes from the bytes (PNG, JPEG, WebP, GIF,
  PDF; text only as strict UTF-8 with a text extension); SVG, HTML and everything else is
  refused. PDFs are opened only in a separate, time- and memory-limited process (`pdfthumb.py`,
  PDFium) to count pages and render a thumbnail. Files are stored under server-made ids, never
  the client's name. They're served only to people who can read their conversation (404
  otherwise) with the sniffed type, `nosniff`, `Content-Disposition` (inline only for photos and
  PDFs), `Cache-Control: private`, and a `sandbox` CSP on everything but PDFs.
- Tests cover visibility, permissions and webhook verification. `deploy.sh` runs them, the
  frontend typecheck and the dependency audits first, and stops if anything fails.

## Logging and monitoring

Logs are structured JSON. They never contain access tokens, link or public tokens, or
transaction and balance data. The operator reviews server logs after each deploy and when
investigating issues; failed webhook verifications and API errors are logged.

## Vulnerability and patch management

- **Scanning**:
  - The server's operating system packages are scanned for known vulnerabilities by
    Google Cloud's OS vulnerability reports (VM Manager), and Debian security updates
    install automatically (`unattended-upgrades`).
  - The server's Python is uv's standalone CPython, which bundles its own OpenSSL, so
    Debian's updates and VM Manager don't cover it. Every deploy installs the newest 3.12
    patch release the pinned uv knows (`infra/upkeep-vm.sh`). When a CPython or OpenSSL
    security release ships, the operator bumps `UV_VERSION` there and deploys, within the
    deadlines below.
  - Dependencies are pinned by lockfiles (`uv.lock`, `bun.lock`). Every deploy runs
    `pip-audit` and `bun audit` and stops on a known vulnerable Python package or a high or
    critical JavaScript advisory.
  - The operator's computer installs operating system security updates automatically and
    runs the platform's built-in malware protection.
- **Patch deadlines**, from when a fix is available:
  - Critical: within 7 days, sooner if it is exploitable in Piglet.
  - High: within 30 days.
  - Moderate and low: with the next routine update, and within 90 days.
- **End of life**: at each quarterly review the operator checks the server OS, Python,
  Node/bun and the main libraries against their end-of-support dates, and upgrades before
  support ends.
- Deploys are scripted and reversible (`deploy.sh`, `--rollback`).

## Retention and deletion

The full schedule and disposal methods are in [RETENTION.md](RETENTION.md). In short:


- The [privacy policy](src/piglet/privacy.html), served at `/app/privacy`, states what is
  collected, who receives it and how long it is kept. People agree to it in the app before
  anything is collected, and the server records the version and time (`privacy.py`).
- Bank data is kept while the bank is connected. Disconnecting a bank removes the Plaid
  Item and deletes its accounts, balances and transactions.
- Removing a person from a space deletes their banks (and removes the Plaid Items), their
  private conversations (with their attached files), unsent uploads and private memories in
  that space. Files they attached in shared conversations stay with those conversations, like
  their messages. Deleting a conversation or a space deletes its files.
- Deleting an account (in Settings) does that for every space the person is in, deletes
  spaces where they are alone, deletes their sessions, passkeys, push addresses and access
  list entry, and anonymizes their user record. Requests by email are handled within 30 days.
- Backups are daily disk snapshots kept for 14 days, so deleted data leaves backups within
  14 days.
- Demo spaces are deleted after 30 days without use, and when reset or deleted (`retention.py`).
- Access list entries are kept until the operator removes them or the person deletes their account.
- Expired sessions, unaccepted invites and operational records (webhook records, sync
  history, usage counters) are deleted after 90 days (`retention.py`), and the database
  overwrites deleted content (`secure_delete`).
- This retention policy is reviewed with the rest of this document, at least quarterly.

## Third parties

- **Plaid**: bank connections and data.
- **Google Cloud**: hosting, Secret Manager, sign-in.
- **Cloudflare**: DNS and TLS proxy.
- **Anthropic**: the model behind Piglet's answers. It receives the conversation (with files
  attached to the messages it's answering, or that it reopens) and the data Piglet looks up to
  answer it, over the API (not used for training under Anthropic's
  commercial terms).
- **Resend**: invite emails (the invited address, the inviter's name and the space's name),
  sent with a sending-only API key from Secret Manager, a few a day per inviter and per address.

## Incident response

If a compromise is suspected, the operator:

1. Contains it: rotates the affected secrets in Secret Manager, revokes sessions, and if
   bank data may be exposed, removes the affected Plaid Items.
2. Investigates from logs and snapshots, and fixes the cause.
3. Notifies affected people and Plaid promptly, and any others the law requires.
4. Records what happened and updates this policy.

## Reporting a vulnerability

Please report security issues privately through this repository's GitHub security advisory
("Report a vulnerability"), not in a public issue.
