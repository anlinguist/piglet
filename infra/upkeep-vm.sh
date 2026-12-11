#!/usr/bin/env bash
# VM settings that must also reach VMs bootstrapped before they changed. Run ON the VM as root;
# bootstrap-vm.sh and every deploy.sh run it. Safe to re-run.
set -euo pipefail
# The server's Python is uv's standalone CPython, which bundles its own OpenSSL: Debian's
# security updates don't cover it. Each run installs the newest 3.12 patch release this uv
# knows, so a CPython or OpenSSL security release means bumping UV_VERSION and deploying
# (SECURITY.md).
UV_VERSION=0.12.21
PY_VERSION=3.12

echo "==> uv ${UV_VERSION} + Python ${PY_VERSION} (newest patch)"
if ! command -v uv >/dev/null || [[ "$(uv --version | awk '{print $2}')" != "$UV_VERSION" ]]; then
  curl -LsSf "https://astral.sh/uv/${UV_VERSION}/install.sh" |
    env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
fi
install -d -m 0755 /opt/uv /opt/uv/python
UV_PYTHON_INSTALL_DIR=/opt/uv/python uv python install --upgrade "$PY_VERSION"
chmod -R a+rX /opt/uv/python

# Server logs are kept about 4 weeks (RETENTION.md). journald's default is size-based only, so
# cap it by age; files rotate weekly so whole files age out close to the limit.
echo "==> journald retention (4 weeks)"
JOURNALD_CONF=$'[Journal]\nMaxRetentionSec=4week\nMaxFileSec=1week\n'
install -d -m 0755 /etc/systemd/journald.conf.d
if [[ "$(cat /etc/systemd/journald.conf.d/piglet.conf 2>/dev/null)"$'\n' != "$JOURNALD_CONF" ]]; then
  printf '%s' "$JOURNALD_CONF" > /etc/systemd/journald.conf.d/piglet.conf
  chmod 0644 /etc/systemd/journald.conf.d/piglet.conf
  systemctl restart systemd-journald
fi
