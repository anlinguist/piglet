# Piglet

A finance agent for the people you share money with. Piglet connects to your banks through
Plaid. Everyone in a **space** (a couple, a family, roommates, a small business, or just you)
can ask it questions, set up piggy banks (a monthly budget), and get summaries and alerts. You
can be in several spaces, and it respects which accounts each person has chosen to share.

Status: the data layer and Plaid sync, the server and webhooks, the agent and conversations,
the phone app (a web app you add to your home screen), spaces, deployment, and proactive
summaries and alerts with push notifications.
Design: [`docs/plans/data-model.md`](docs/plans/data-model.md).

## Keys and secrets

| What | Needed for | Where it comes from |
|---|---|---|
| Plaid client id and secret | Banks | Your own Plaid account (Dashboard → Developers → Keys). Sandbox keys work right away |
| Google OAuth client id and secret | Sign-in (not for `local` dev, which skips it) | A "Web application" OAuth client in Google Cloud, with `<base url>/app/auth/google/callback` as a redirect URI |
| Anthropic API key | The agent (without one the app runs with Piglet's replies off) | console.anthropic.com |
| Resend API key | Optional: emailing invites (they work in the app without it) | A sending-only key from resend.com, with your sending domain verified there |
| Fernet key | Encrypting Plaid access tokens at rest | Generated: `uv run python -c 'from piglet.crypto import generate_key; print(generate_key())'` |
| VAPID private key | Optional: push notifications | Generated: `uv run python -c 'from piglet.webpush import generate_vapid_key; print(generate_vapid_key())'` |

Locally these go in `.env` (`PLAID_CLIENT_ID`, `PLAID_SECRET`, `GOOGLE_CLIENT_ID`,
`GOOGLE_CLIENT_SECRET`, `ANTHROPIC_API_KEY`, `RESEND_API_KEY` with `INVITE_EMAIL_FROM`,
`PIGLET_FERNET_KEY`, `VAPID_PRIVATE_KEY` with `VAPID_SUBJECT`; see `.env.example`). In
production they live in Secret Manager (`infra/setup.sh` generates the Fernet and VAPID keys
there). Keep the Fernet key as long as you keep the database: without it the stored Plaid
access tokens can't be decrypted.

## Plaid costs

Self-hosting Piglet means using your own Plaid account; Piglet doesn't come with one. The
sandbox is free. For real banks, new US and Canadian teams start on Plaid's Trial plan, which
allows 10 Production Items (connected banks) for the life of the team; after that, Items are
billed per Item on a paid plan. Check Plaid's current pricing before you connect real banks.

## Run it locally

You need [uv](https://docs.astral.sh/uv/) and [bun](https://bun.sh). In `.env`, set
`PLAID_CLIENT_ID`, `PLAID_SECRET` (sandbox keys), `PIGLET_FERNET_KEY` and
`DEV_NO_AUTH_EMAIL` (the email you'll act as; that user is created on first use, and it is
refused unless the server is on localhost). Add `ANTHROPIC_API_KEY` to talk to Piglet.

```bash
uv sync
cp .env.example .env && chmod 600 .env   # then fill in the keys above
scripts/dev-piglet.sh local              # http://localhost:5173/app/ (Vite) against the server on :8002
```

The app starts with first-run setup: create a space, then connect a sandbox bank (Plaid's
sandbox sign-in is `user_good` / `pass_good`). State lives in `data/dev` (gitignored). With
`PIGLET_FAKE_PLAID=1` you don't need Plaid keys at all. `scripts/dev-piglet.sh phone` serves
the app to your phone through a Cloudflare Tunnel with real Google sign-in; its header
comment lists what it needs.

## Try the CLI against the Plaid sandbox

With `.env` set up as above:

```bash
uv run piglet-admin init
uv run piglet-admin create-space --name Riveras --owner-email you@example.com --owner-name Alex
uv run piglet-admin sandbox-link --email you@example.com      # links "First Platypus Bank"
uv run piglet-admin accounts --email you@example.com
uv run piglet-admin spending --email you@example.com --from 2026-01-01 --to 2026-12-31
```

The sandbox can take a few seconds to generate transaction history after linking. If
the first sync shows 0 added, run `uv run piglet-admin sync` again.

To see alerts and push notifications without waiting on the bank, make up a purchase (dev
only; refused with `PLAID_ENV=production`). It goes through the same path as a synced one,
and the running server's proactive loop sends any alert within a minute:

```bash
uv run piglet-admin fake-purchase --email you@example.com --amount 42.50 --merchant "Corner Cafe" --primary FOOD_AND_DRINK
uv run piglet-admin fake-purchase --email you@example.com --amount 650 --merchant "Sofa World"   # a large charge
```

`piglet-admin` reads `.env` (gitignored) for anything not already in the
environment.

## Deploy (one small GCP VM)

Piglet runs on its own e2-micro behind Cloudflare: Caddy terminates TLS with a Cloudflare
Origin certificate, the firewall admits only Cloudflare on 443, SSH goes through IAP, and
secrets (the Fernet key, the Plaid secret, the Google client secret, the Anthropic key, the
VAPID key and the optional Resend key) live in Secret Manager, readable only by the VM's
service account. Without Cloudflare, set `BEHIND_CLOUDFLARE=false` in `infra/config.env`: the
firewall then opens 80 and 443 and Caddy gets a certificate itself. The database is SQLite on the boot
disk, which gets a daily snapshot (kept 14 days).

```bash
cp infra/config.env.example infra/config.env   # project, zone, domain, Plaid/Google client ids, ALLOWED_EMAILS
./infra/setup.sh                               # service account, secrets, static IP, firewall, VM, snapshots
# add secret values (Plaid, Google, Anthropic, and Resend if invites should be emailed), a
# proxied DNS record, the Origin cert in /etc/caddy/certs, and the redirect URI
# https://<domain>/app/auth/google/callback on the Google OAuth client
./deploy.sh --bootstrap                        # first time; afterwards just ./deploy.sh
```

`deploy.sh` builds the web app locally, uploads the tracked files, runs `uv sync --frozen`,
writes the settings from `infra/config.env` into `/etc/piglet/env`, and restarts the service
(`--rollback` returns to the previous release). On the VM, `sudo piglet-admin …` runs the
CLI as the service user.

### Who can sign in

People already in a space, and anyone with a live invite, can always sign in. Beyond them:

- **While the Google OAuth app is unpublished** ("Testing" in Google Cloud's OAuth consent
  screen), Google itself lets in only the test users listed there, so add each person there
  first, whatever Piglet allows.
- **After publishing it**, any Google account can reach Piglet's sign-in, and Piglet decides:
  - `ALLOWED_EMAILS` in `infra/config.env` (redeploy to change it): full access, meaning they can
    sign in and create real spaces. `*` lets in anyone.
  - Piglet's own access list, changed on the VM with no redeploy and checked on every request:

    ```bash
    sudo piglet-admin access add sam@example.com                 # full access
    sudo piglet-admin access add pat@example.com --demo --note "beta"   # the demo only; re-adding changes the level
    sudo piglet-admin access remove pat@example.com              # signed out on their next request
    sudo piglet-admin access list
    ```

  - `DEMO_ENABLED` decides who else gets in to try the demo (made-up data, nothing real):
    `open` (the default, also `true`): anyone with a Google account; `list`: only
    `ALLOWED_EMAILS` and the access list; `off` (also `false`): no demos, so a `--demo` grant
    lets nobody in. With demos off, anyone who can sign in may create a space, as before demos.

Someone removed from the list stays signed in if something else still admits them (a space
they're in, an invite, `ALLOWED_EMAILS`, or `DEMO_ENABLED=open`); `access remove` says which. Their
demo isn't deleted: it's swept 30 days after they last used it, so adding them back within
that time gives it back.

## Tests

```bash
uv run pytest                 # Plaid and Claude are mocked: no keys needed
uv run pip-audit
cd web && bun run typecheck
```

CI (`.github/workflows/ci.yml`) runs these, the web build and `bun audit` on every push and
pull request.
