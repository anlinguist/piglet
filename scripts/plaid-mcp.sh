#!/usr/bin/env bash
# Launch Plaid's sandbox dev MCP server (docs search, sandbox tokens, webhook simulation)
# with the keys from .env, so no secret is written into the tracked .mcp.json.
# stdout is the MCP stdio channel: everything else goes to stderr.
set -euo pipefail
cd "$(dirname "$0")/.."

get() {  # value of KEY in .env, inline comment and surrounding quotes stripped
  sed -n "s/^$1=//p" .env 2>/dev/null | tail -1 | sed -E 's/[[:space:]]+#.*$//; s/^["'\'']//; s/["'\'']$//'
}

env_name="${PLAID_ENV:-$(get PLAID_ENV)}"
if [[ "${env_name:-sandbox}" != "sandbox" ]]; then
  echo "plaid-mcp: PLAID_ENV is '$env_name'; this server is sandbox-only, refusing to pass it a non-sandbox secret." >&2
  exit 1
fi

export PLAID_CLIENT_ID="${PLAID_CLIENT_ID:-$(get PLAID_CLIENT_ID)}"
export PLAID_SECRET="${PLAID_SECRET:-$(get PLAID_SECRET)}"
if [[ -z "$PLAID_CLIENT_ID" || -z "$PLAID_SECRET" ]]; then
  echo "plaid-mcp: set PLAID_CLIENT_ID and PLAID_SECRET (sandbox) in .env" >&2
  exit 1
fi

exec uvx --quiet mcp-server-plaid@0.1.1
