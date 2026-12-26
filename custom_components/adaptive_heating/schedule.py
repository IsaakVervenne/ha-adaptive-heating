"""Turn a schedule helper's week into targets for the coming hours."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, time, timedelta
from typing import Any

from .const import MAX_TARGET, MIN_TARGET

_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_END_OF_DAY = time(23, 59, 59)


def _as_time(value: time | str) -> time:
    return value if isinstance(value, time) else time.fromisoformat(value)


def _block_temperature(block: Mapping[str, Any], comfort: float) -> float:
    """A block may carry its own temperature in its extra data: `temperature: 21`. Impossible ones are ignored."""
    try:
        own = float((block.get("data") or {}).get("temperature", comfort))
    except TypeError, ValueError:
        return comfort
    return own if MIN_TARGET <= own <= MAX_TARGET else comfort


def changes_from_week(
    week: Mapping[str, list[Mapping[str, Any]]], now: datetime, comfort: float, eco: float
) -> list[tuple[datetime, float]]:
    """Return (moment, target) from the block in force now until the end of tomorrow.

    `now` must be in local time: a schedule means wall-clock time, also on the days the clock changes.
    """
    blocks = []
    for offset in range(-1, 2):
        day = now.date() + timedelta(days=offset)
        for block in week.get(_DAYS[day.weekday()], []):
            start, end = _as_time(block["from"]), _as_time(block["to"])
            begins = datetime.combine(day, start, now.tzinfo)
            if end >= _END_OF_DAY:
                ends = datetime.combine(day + timedelta(days=1), time(0), now.tzinfo)
            else:
                ends = datetime.combine(day, end, now.tzinfo)
            blocks.append((begins, ends, _block_temperature(block, comfort)))
    blocks.sort(key=lambda block: block[0].timestamp())

    changes: list[tuple[datetime, float]] = [
        (datetime.combine(now.date() - timedelta(days=1), time(0), now.tzinfo), eco)
    ]
    for begins, ends, temperature in blocks:
        if changes[-1][0].timestamp() == begins.timestamp():
            changes.pop()  # the previous block ends where this one starts
        changes.append((begins, temperature))
        changes.append((ends, eco))
    merged: list[tuple[datetime, float]] = []
    for moment, target in changes:
        if merged and merged[-1][1] == target:
            continue
        merged.append((moment, target))
    current = max(i for i, (moment, _) in enumerate(merged) if moment.timestamp() <= now.timestamp())
    return merged[current:]
