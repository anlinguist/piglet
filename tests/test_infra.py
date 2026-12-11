"""The deploy scripts keep the promises SECURITY.md and RETENTION.md make about them (they run
against GCP, so these only check what the scripts say and that they parse)."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read(path: str) -> str:
    return (ROOT / path).read_text()


def test_scripts_parse():
    for script in [*sorted((ROOT / "infra").glob("*.sh")), ROOT / "deploy.sh", *sorted((ROOT / "scripts").glob("*.sh"))]:
        subprocess.run(["bash", "-n", str(script)], check=True)


def test_ssh_is_iap_only_and_backups_expire():
    setup = read("infra/setup.sh")
    # Denies SSH/RDP from anywhere ahead of the default network's allow rules (priority 65534),
    # behind the IAP allow.
    assert "--action=DENY --rules=tcp:22,tcp:3389 --source-ranges=0.0.0.0/0" in setup
    assert "35.235.240.0/20" in setup and "--priority=1000" in setup and "--priority=1100" in setup
    assert "--on-source-disk-delete=apply-retention-policy" in setup and "--on-source-disk-delete=keep" not in setup
    assert '!= "APPLY_RETENTION_POLICY"' in setup  # an older schedule is caught


def test_every_deploy_patches_python_and_caps_logs():
    upkeep = read("infra/upkeep-vm.sh")
    assert "uv python install --upgrade" in upkeep
    assert "MaxRetentionSec=4week" in upkeep and "systemctl restart systemd-journald" in upkeep
    assert 'bash "$D/infra/upkeep-vm.sh"' in read("deploy.sh")
    assert 'bash "$SRC/infra/upkeep-vm.sh"' in read("infra/bootstrap-vm.sh")
