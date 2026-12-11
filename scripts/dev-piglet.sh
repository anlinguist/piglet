#!/usr/bin/env bash
# Run the Piglet server locally against the Plaid sandbox.
#
#   scripts/dev-piglet.sh local   http://localhost:5173/app/ (Vite hot reload) against the server on
#                                 :8002, no Google sign-in (DEV_NO_AUTH_EMAIL).
#   scripts/dev-piglet.sh phone   Your phone over HTTPS through a named Cloudflare Tunnel at
#                                 $PIGLET_DEV_URL: real Google sign-in, and Plaid sandbox
#                                 webhooks reach this machine (sandbox Items are re-pointed
#                                 at $PIGLET_DEV_URL/plaid/webhook on start).
#
# Reads .env. Phone mode needs PIGLET_DEV_URL, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, and
# either CLOUDFLARE_TUNNEL_TOKEN (a tunnel created in the Cloudflare dashboard, with a public
# hostname <host> -> http://localhost:8002) or CLOUDFLARE_TUNNEL (a locally managed tunnel:
# cloudflared tunnel create <name> && cloudflared tunnel route dns <name> <host>).
# Also add https://<host>/app/auth/google/callback as a redirect URI on your Google OAuth client.
# State lives in $DATA_DIR (default data/dev, gitignored).
set -euo pipefail
cd "$(dirname "$0")/.."
MODE="${1:-local}"

get() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -1 | sed -E 's/[[:space:]]+#.*$//; s/^["'\'']//; s/["'\'']$//'; }

export DATA_DIR="${DATA_DIR:-data/dev}" HOST=127.0.0.1 PORT="${PORT:-8002}" LOG_LEVEL="${LOG_LEVEL:-INFO}"
mkdir -p "$DATA_DIR" && chmod 700 data "$DATA_DIR"
[[ "$(get PLAID_ENV)" == "production" ]] && { echo "dev-piglet.sh is sandbox-only (PLAID_ENV=production in .env)"; exit 1; }

pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT INT TERM

case "$MODE" in
  local)
    export PUBLIC_BASE_URL="http://localhost:$PORT"
    export DEV_NO_AUTH_EMAIL="${DEV_NO_AUTH_EMAIL:-$(get DEV_NO_AUTH_EMAIL)}"
    : "${DEV_NO_AUTH_EMAIL:?set DEV_NO_AUTH_EMAIL in .env (that user is created on first use)}"
    uv run piglet-admin init >/dev/null
    (cd web && bun install --silent)
    uv run piglet-server & pids+=($!)
    echo "==> Piglet: http://localhost:5173/app/  (as $DEV_NO_AUTH_EMAIL; Ctrl-C to stop)"
    (cd web && bun run dev) & pids+=($!)
    wait
    ;;
  phone)
    url="$(get PIGLET_DEV_URL)"; tunnel="$(get CLOUDFLARE_TUNNEL)"; token="$(get CLOUDFLARE_TUNNEL_TOKEN)"
    : "${url:?set PIGLET_DEV_URL in .env}"
    [[ -n "$tunnel" || -n "$token" ]] || { echo "set CLOUDFLARE_TUNNEL_TOKEN (or CLOUDFLARE_TUNNEL) in .env"; exit 1; }
    [[ -n "$(get GOOGLE_CLIENT_ID)" && -n "$(get GOOGLE_CLIENT_SECRET)" ]] || { echo "set GOOGLE_CLIENT_ID/SECRET in .env"; exit 1; }
    command -v cloudflared >/dev/null || { echo "Install cloudflared: brew install cloudflared"; exit 1; }
    export PUBLIC_BASE_URL="$url"
    export DEV_NO_AUTH_EMAIL=""  # publicly reachable: real Google sign-in only (empty, so .env cannot fill it)
    uv run piglet-admin init >/dev/null
    # The server serves web/'s build; rebuild on save (refresh the phone to see changes).
    (cd web && bun install --silent && bun run build >/dev/null)
    (cd web && bunx vite build --watch >/dev/null 2>&1) & pids+=($!)
    uv run piglet-server & pids+=($!)
    if [[ -n "$token" ]]; then
      # Token via env (TUNNEL_TOKEN), not argv, so it doesn't show up in ps.
      TUNNEL_TOKEN="$token" cloudflared tunnel --no-autoupdate run & pids+=($!)
    else
      cloudflared tunnel --no-autoupdate run --url "http://127.0.0.1:$PORT" "$tunnel" & pids+=($!)
    fi
    # Point existing sandbox Items' webhooks at this URL (new links get it from the link token).
    for _ in $(seq 1 20); do curl -sf -o /dev/null "http://127.0.0.1:$PORT/healthz" -H "Host: ${url#https://}" && break; sleep 0.5; done
    kill -0 "${pids[0]}" 2>/dev/null || { echo "piglet-server failed to start (see above)"; exit 1; }
    uv run piglet-admin set-webhooks || true
    echo "==> Piglet: $url/app/  (Ctrl-C to stop)"
    wait
    ;;
  *) echo "usage: $0 local|phone"; exit 2 ;;
esac
