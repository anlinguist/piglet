#!/usr/bin/env bash
# One-time VM setup. Run ON the VM as root from an unpacked release dir; deploy.sh --bootstrap
# does this for you. Safe to re-run.
set -euo pipefail
DOMAIN="${DOMAIN:-}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"

export DEBIAN_FRONTEND=noninteractive

echo "==> Packages"
apt-get update -q
apt-get install -y -q curl ca-certificates gnupg debian-keyring debian-archive-keyring \
  apt-transport-https unattended-upgrades sqlite3
# Security updates applied automatically.
dpkg-reconfigure -f noninteractive unattended-upgrades

echo "==> 1G swapfile (headroom for e2-micro's 1GB RAM during uv sync)"
if [[ ! -f /swapfile ]]; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
  sysctl -q vm.swappiness=10 && echo 'vm.swappiness=10' > /etc/sysctl.d/99-swappiness.conf
fi

echo "==> Caddy (official Cloudsmith repo)"
if ! command -v caddy >/dev/null; then
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key |
    gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
    -o /etc/apt/sources.list.d/caddy-stable.list
  chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q
  apt-get install -y -q caddy
fi

# uv, Python and journald retention (deploy.sh re-runs this on every deploy).
bash "$SRC/infra/upkeep-vm.sh"

echo "==> Service user and directories"
id piglet >/dev/null 2>&1 ||
  useradd --system --home-dir /var/lib/piglet --shell /usr/sbin/nologin piglet
install -d -m 0700 -o piglet -g piglet /var/lib/piglet
install -d -m 0755 -o root -g root /opt/piglet /opt/piglet/releases
install -d -m 0750 -o root -g piglet /etc/piglet
install -d -m 0750 -o root -g caddy /etc/caddy/certs

echo "==> Config /etc/piglet/env"
if [[ ! -f /etc/piglet/env ]]; then
  PROJECT_ID=$(curl -fsS -H 'Metadata-Flavor: Google' \
    http://metadata.google.internal/computeMetadata/v1/project/project-id || true)
  sed -e "s|^GCP_PROJECT=.*|GCP_PROJECT=${PROJECT_ID}|" "$SRC/infra/piglet.env.example" > /etc/piglet/env
fi
chown root:piglet /etc/piglet/env
chmod 0640 /etc/piglet/env

echo "==> systemd unit + Caddyfile"
install -m 0644 "$SRC/infra/piglet.service" /etc/systemd/system/piglet.service
systemctl daemon-reload
systemctl enable piglet
if [[ -n "$DOMAIN" ]]; then
  DOMAIN="$DOMAIN" bash "$SRC/infra/render-caddy.sh"
fi

echo "==> Admin helper /usr/local/sbin/piglet-admin"
cat > /usr/local/sbin/piglet-admin <<'EOF'
#!/usr/bin/env bash
# Runs the operator CLI as the service user with the service's config.
set -euo pipefail
exec sudo -u piglet bash -c 'set -a; . /etc/piglet/env; set +a; umask 077; cd /var/lib/piglet; \
  exec /opt/piglet/current/.venv/bin/piglet-admin "$@"' _ "$@"
EOF
chmod 0755 /usr/local/sbin/piglet-admin

echo "Bootstrap complete."
