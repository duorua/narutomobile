import pytest

from agent.utils.secret_realm_sweep import decrement_confirmed, parse_sweep_count, sweep_allowed


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("0/5", 0), ("5／5", 5), (" 3 / 5 ", 3), ("05", None), ("6/5", None), ("3/6", None), ("5", None), (None, None)],
)
def test_parse_sweep_count(raw, expected):
    assert parse_sweep_count(raw) == expected


@pytest.mark.parametrize(
    ("completed", "target", "available", "locked", "expected"),
    [
        (0, 3, 5, False, True),
        (2, 3, 4, False, True),
        (3, 3, 5, False, False),
        (0, 3, 0, False, False),
        (0, 3, None, False, False),
        (0, 3, 5, True, False),
        (0, 3, 6, False, False),
    ],
)
def test_sweep_allowed(completed, target, available, locked, expected):
    assert sweep_allowed(completed=completed, target=target, available=available, locked=locked) is expected


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [(5, 4, True), (1, 0, True), (3, 3, False), (5, 3, False), (0, 0, False), (1, None, False)],
)
def test_decrement_confirmed(before, after, expected):
    assert decrement_confirmed(before, after) is expected
