"""Pure policy for the normal Secret Realm sweep workflow."""

import re

MAX_SWEEPS = 5


def parse_sweep_count(raw: str | None) -> int | None:
    """Read the displayed remaining/5 count; fail closed on ambiguous OCR."""
    if not raw:
        return None
    match = re.fullmatch(r"\s*([0-5])\s*[/／]\s*5\s*", raw)
    return int(match[1]) if match else None


def sweep_allowed(*, completed: int, target: int, available: int | None, locked: bool = False) -> bool:
    """Use the total target and current game balance, not a user sweep cap."""
    return 0 <= completed < target and available is not None and 0 < available <= MAX_SWEEPS and not locked


def decrement_confirmed(before: int, after: int | None) -> bool:
    """Exactly one sweep must have been consumed, not merely a changed number."""
    return 1 <= before <= MAX_SWEEPS and after == before - 1
