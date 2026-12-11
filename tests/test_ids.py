from __future__ import annotations

import pytest

from piglet.ids import check_id, new_id, ulid


def test_ids_sort_in_creation_order_within_a_millisecond():
    ids = [ulid(now_ms=1_700_000_000_000) for _ in range(1000)]
    assert ids == sorted(ids) and len(set(ids)) == 1000


def test_check_id():
    acct = new_id("acct")
    assert check_id(acct, "acct") == acct
    for bad in (None, 3, "acct_x", new_id("txn"), acct + "/../"):
        with pytest.raises(ValueError):
            check_id(bad, "acct")
    with pytest.raises(ValueError):
        new_id("nope")
