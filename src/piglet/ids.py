"""Prefixed ULIDs: ``acct_01J9Z…``. Sortable by creation time, and the prefix makes
it impossible to pass a thread id where an account id is expected without noticing."""

from __future__ import annotations

import os
import re
import threading
import time

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32

PREFIXES = {
    "usr", "sp", "inv", "conn", "acct", "txn", "cat", "rule", "bud", "goal", "rec",
    "th", "log", "msg", "mem", "sync", "aud", "prop", "pig", "move", "sec", "auto", "gev", "att", "exp",
}


_lock = threading.Lock()
_last = 0


def ulid(now_ms: int | None = None) -> str:
    """Monotonic within this process: ids made in the same millisecond still sort in
    creation order (messages and log entries are ordered by id)."""
    global _last
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    with _lock:
        n = (ms << 80) | int.from_bytes(os.urandom(10), "big")
        if n <= _last:
            n = _last + 1
        _last = n
    out = []
    for _ in range(26):
        out.append(_ALPHABET[n & 31])
        n >>= 5
    return "".join(reversed(out))


def new_id(prefix: str) -> str:
    if prefix not in PREFIXES:
        raise ValueError(f"unknown id prefix {prefix!r}")
    return f"{prefix}_{ulid()}"


_ID_RE = re.compile(r"^([a-z]+)_[0-9A-HJKMNP-TV-Z]{26}$")


def check_id(value: object, prefix: str) -> str:
    """Validate an id that came from outside (an API body, a tool argument)."""
    if not isinstance(value, str):
        raise ValueError(f"expected a {prefix} id")
    m = _ID_RE.match(value)
    if not m or m.group(1) != prefix:
        raise ValueError(f"expected a {prefix} id")
    return value


def valid_id(value: object, prefix: str) -> bool:
    try:
        check_id(value, prefix)
    except ValueError:
        return False
    return True
