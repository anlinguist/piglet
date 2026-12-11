"""Local development: load ``.env`` (gitignored; copy .env.example to start).

Only fills variables that aren't already set, so real environment variables (and
systemd's EnvironmentFile in production) always win. Values are never logged.
"""

from __future__ import annotations

import os
import re
from pathlib import Path


def load_env_file(path: str | Path = ".env") -> None:
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), _value(value))


def _value(raw: str) -> str:
    """``KEY=value  # comment`` -> ``value``; quoted values are kept verbatim."""
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()
