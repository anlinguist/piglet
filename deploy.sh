#!/usr/bin/env bash
# Build the web app, push the working tree to the VM over IAP, build the venv, switch release,
# restart. Settings in infra/config.env (PLAID_ENV, GOOGLE_CLIENT_ID, …) are written into
# /etc/piglet/env on every deploy.
#   ./deploy.sh               deploy
#   ./deploy.sh --bootstrap   first time: also run infra/bootstrap-vm.sh on the VM
#   ./deploy.sh --rollback    point 'current' at the previous release and restart
# Tests, the frontend typecheck and the dependency audits run first; a failure stops the
# deploy (SECURITY.md).
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck disable=SC1091
source infra/config.env
# shellcheck disable=SC1091
source infra/gcloud-python.sh

MODE=deploy
for arg in "$@"; do
  case "$arg" in
    --bootstrap|--rollback) MODE="$arg" ;;
    *) echo "unknown argument: $arg"; exit 2 ;;
  esac
done
SSH=(gcloud compute ssh "$VM_NAME" --project "$PROJECT" --zone "$ZONE" --tunnel-through-iap)

if [[ "$MODE" == "--rollback" ]]; then
  "${SSH[@]}" --command "sudo bash -euo pipefail -c '
    cd /opt/piglet/releases
    cur=\$(basename \$(readlink -f /opt/piglet/current))
    prev=\$(ls -1t | grep -vx \"\$cur\" | head -1)
    [[ -n \"\$prev\" ]] || { echo no previous release; exit 1; }
    ln -sfn /opt/piglet/releases/\$prev /opt/piglet/current
    systemctl restart piglet && echo rolled back to \$prev'"
  exit 0
fi

[[ -f uv.lock ]] || { echo "uv.lock missing; run 'uv lock'"; exit 1; }

echo "==> Tests"
uv run pytest -q -x >/dev/null || { echo "tests failed (run: uv run pytest); not deploying"; exit 1; }
(cd web && bun run typecheck >/dev/null) || { echo "web typecheck failed; not deploying"; exit 1; }
echo "==> Dependency audit"
uv run pip-audit >/dev/null 2>&1 || { echo "pip-audit found vulnerable packages (run: uv run pip-audit); not deploying"; exit 1; }
(cd web && bun audit --audit-level=high >/dev/null 2>&1) || { echo "bun audit found high/critical advisories (run: cd web && bun audit); not deploying"; exit 1; }
REL="$(date -u +%Y%m%d%H%M%S)-$(git rev-parse --short HEAD 2>/dev/null || echo nogit)"
BUNDLE="$(mktemp -t piglet.XXXXXX).tgz"
trap 'rm -f "$BUNDLE"' EXIT

# Build the frontend locally (the VM never runs Node). The output is gitignored, so it is
# added to the bundle explicitly below.
echo "==> Building web app"
command -v bun >/dev/null || { echo "bun is required to build web/ (https://bun.sh)"; exit 1; }
(cd web && bun install --frozen-lockfile >/dev/null && bun run build >/dev/null)
[[ -f src/piglet/web_dist/index.html ]] || { echo "web build produced no index.html"; exit 1; }

# Tracked + untracked-but-not-ignored files only (never .venv, .env, data, private/),
# plus the built frontend.
{ git ls-files -co --exclude-standard -z
  find src/piglet/web_dist -type f -print0
} | COPYFILE_DISABLE=1 tar --no-xattrs --null -czf "$BUNDLE" -T -
echo "==> Uploading release $REL"
gcloud compute scp "$BUNDLE" "$VM_NAME:/tmp/piglet-$REL.tgz" \
  --project "$PROJECT" --zone "$ZONE" --tunnel-through-iap

"${SSH[@]}" --command "sudo env REL='$REL' MODE='$MODE' DOMAIN='$DOMAIN' \
  S_PUBLIC_BASE_URL='https://$DOMAIN' S_PLAID_ENV='$PLAID_ENV' S_PLAID_CLIENT_ID='$PLAID_CLIENT_ID' \
  S_GOOGLE_CLIENT_ID='$GOOGLE_CLIENT_ID' S_ALLOWED_EMAILS='$ALLOWED_EMAILS' \
  S_AGENT_MODEL='$AGENT_MODEL' S_CLASSIFIER_MODEL='$CLASSIFIER_MODEL' S_VAPID_SUBJECT='$VAPID_SUBJECT' \
  S_DEMO_ENABLED='${DEMO_ENABLED:-open}' S_DEMO_AGENT_MODEL='${DEMO_AGENT_MODEL:-claude-haiku-5-5}' \
  S_PRIVACY_CONTACT='${PRIVACY_CONTACT:-}' S_INVITE_EMAIL_FROM='${INVITE_EMAIL_FROM:-}' \
  S_RESEND_API_KEY_SECRET_NAME=piglet-resend-api-key \
  S_VAPID_PRIVATE_KEY_SECRET_NAME=piglet-vapid-private-key bash -s" <<'REMOTE'
set -euo pipefail
D=/opt/piglet/releases/$REL
mkdir -p "$D"
tar -xzf "/tmp/piglet-$REL.tgz" -C "$D"
rm -f "/tmp/piglet-$REL.tgz"
chown -R root:root "$D"
chmod -R go-w,a+rX "$D"

if [[ "$MODE" == "--bootstrap" ]]; then
  bash "$D/infra/bootstrap-vm.sh"
else
  # Python patch releases and journald retention, for VMs bootstrapped before they changed.
  bash "$D/infra/upkeep-vm.sh"
fi

echo "==> /etc/piglet/env"
for var in $(env | sed -n 's/^S_\([A-Z_]*\)=.*/\1/p'); do
  val="S_$var"; val="${!val}"
  # Quote values with spaces or shell characters (e.g. "Piglet <addr>"): the file is read by
  # systemd and also sourced by bash (piglet-admin), and both accept single quotes.
  [[ "$val" =~ ^[A-Za-z0-9_@.:/,*+=-]*$ ]] || val="'$val'"
  if grep -q "^$var=" /etc/piglet/env; then
    sed -i "s|^$var=.*|$var=$val|" /etc/piglet/env
  else
    echo "$var=$val" >> /etc/piglet/env
  fi
done

echo "==> uv sync (frozen, no dev deps)"
cd "$D"
UV_PYTHON_INSTALL_DIR=/opt/uv/python UV_CACHE_DIR=/var/cache/uv UV_PYTHON_DOWNLOADS=never \
  uv sync --frozen --no-dev --python 3.12 -q
chmod -R a+rX "$D/.venv"

# Pick up unit and Caddyfile changes on every deploy.
if ! cmp -s "$D/infra/piglet.service" /etc/systemd/system/piglet.service; then
  install -m 0644 "$D/infra/piglet.service" /etc/systemd/system/piglet.service
  systemctl daemon-reload
fi
out=$(DOMAIN="$DOMAIN" bash "$D/infra/render-caddy.sh" 2>&1) || { echo "$out"; exit 1; }

ln -sfn "$D" /opt/piglet/current
systemctl restart piglet
for i in $(seq 1 60); do  # e2-micro cold start can take ~30s
  if curl -fsS http://127.0.0.1:8002/healthz >/dev/null 2>&1; then
    echo "==> piglet healthy: $REL"; break
  fi
  sleep 1
  if [[ $i == 60 ]]; then
    echo "!! service did not become healthy; recent logs:"
    journalctl -u piglet -n 40 --no-pager
    exit 1
  fi
done

# Keep the 3 newest releases.
cd /opt/piglet/releases && ls -1t | tail -n +4 | xargs -r rm -rf
REMOTE
