"""The shared value rules: exact counts, finite amounts, object guards, skip merging."""

from __future__ import annotations

from ..values import money


def test_money_accepts_numbers_and_numeric_strings_only() -> None:
    assert money(None, "c") is None and money("0.25", "c") == 0.25 and money(3, "c") == 3.0
    for bad in (True, "n/a", float("nan"), [1], 10**400):
        try:
            money(bad, "c")
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} must be a ValueError")
