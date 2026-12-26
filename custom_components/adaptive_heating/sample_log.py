"""Five-minute log of what the model learns from: room, outdoor temperature and heating. Kept for two weeks."""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from .model import STEP_SECONDS, Series, sun_height

KEEP = 14 * 24 * 3600 // STEP_SECONDS
_BRIDGE = 6  # steps: a restart or a sensor that drops out shortly must not stop the model for hours
_OUTDOOR_HOLD = 36  # steps an old outdoor temperature may stand in for a missing one


class SampleLog:
    """Rows on a fixed grid of unix time.

    A row holds the temperatures at that moment and the share of the five minutes before it that the heat was on.
    """

    def __init__(self) -> None:
        self.first: int | None = None
        self._rows: list[tuple[float, float, float, bool]] = []

    def __len__(self) -> int:
        return len(self._rows)

    @property
    def last(self) -> int | None:
        """Grid number of the newest row."""
        return None if self.first is None else self.first + len(self._rows) - 1

    def add(self, now: float, room: float | None, outdoor: float | None, heat: float, disturbed: bool) -> None:
        """Store the row for the step that `now` falls in. Skipped steps become missing rows."""
        slot = int(now // STEP_SECONDS)
        if self.first is None:
            self.first = slot
        if slot < self.first:
            self.first, self._rows = slot, []
        elif slot < self.last:  # the clock went back: these rows lie in the future now
            del self._rows[slot - self.first :]
        elif slot == self.last:
            return  # same step again
        missing = slot - self.first - len(self._rows)
        if missing > KEEP:
            self.first, self._rows, missing = slot, [], 0
        self._rows += [(math.nan, math.nan, math.nan, False)] * missing
        self._rows.append((_number(room), _number(outdoor), min(1.0, max(0.0, heat)), disturbed))
        surplus = len(self._rows) - KEEP
        if surplus > 0:
            del self._rows[:surplus]
            self.first += surplus

    def fill(self, first: int, room: Sequence[float], outdoor: Sequence[float], heat: Sequence[float]) -> None:
        """Start from history: replace the log with these columns."""
        self.first = first
        rows = zip(room, outdoor, heat, strict=True)
        self._rows = [(float(r), float(o), float(h), False) for r, o, h in rows][-KEEP:]
        self.first += len(room) - len(self._rows)

    def series(self, latitude: float, longitude: float) -> Series:
        """The log as arrays for the model."""
        rows = np.array(self._rows, float).reshape(-1, 4)
        time = (self.first or 0) * float(STEP_SECONDS) + np.arange(len(rows)) * STEP_SECONDS
        room, bridged = _bridge(rows[:, 0], _BRIDGE)
        share, _ = _bridge(rows[:, 2], _BRIDGE)
        return Series(
            time=time,
            room=room,
            outdoor=_hold(rows[:, 1], _OUTDOOR_HOLD),
            heat=np.r_[share[1:], share[-1:]],  # the model wants the heat after each moment, not before it
            disturbed=rows[:, 3].astype(bool) | bridged,  # not measured: nothing to learn from
            sun=sun_height(time, latitude, longitude),
        )

    def dropping(self, minutes: int = 15, kelvin: float = 0.75) -> bool:
        """True when the room cooled at least this much this fast: probably a door or window."""
        steps = minutes * 60 // STEP_SECONDS
        recent = [row[0] for row in self._rows[-steps - 1 :]]
        if len(recent) < 2 or math.isnan(recent[-1]):
            return False
        return float(np.nanmax(recent)) - recent[-1] >= kelvin

    def as_dict(self) -> dict:
        """Compact form for storage."""
        columns = [[None if math.isnan(row[c]) else round(row[c], 2) for row in self._rows] for c in range(3)]
        flags = [i for i, row in enumerate(self._rows) if row[3]]
        return {"first": self.first, "room": columns[0], "outdoor": columns[1], "heat": columns[2], "disturbed": flags}

    @classmethod
    def from_dict(cls, data: dict) -> SampleLog:
        """Read what `as_dict` wrote."""
        log = cls()
        log.first = data["first"]
        flags = set(data["disturbed"])
        rows = zip(data["room"], data["outdoor"], data["heat"], strict=True)
        log._rows = [(_number(r), _number(o), _number(h), i in flags) for i, (r, o, h) in enumerate(rows)]
        return log


def _number(value: float | None) -> float:
    return math.nan if value is None else float(value)


def _hold(values: np.ndarray, limit: int) -> np.ndarray:
    """Fill gaps with the last value, for at most `limit` steps."""
    index = np.arange(len(values))
    known = np.where(np.isnan(values), -1, index)
    last = np.maximum.accumulate(known) if len(values) else known
    usable = (last >= 0) & (index - last <= limit)
    return np.where(usable, values[np.clip(last, 0, None)], np.nan)


def _bridge(values: np.ndarray, limit: int) -> tuple[np.ndarray, np.ndarray]:
    """Draw a straight line over gaps of at most `limit` steps. Also returns which steps were filled."""
    missing = np.isnan(values)
    known = np.flatnonzero(~missing)
    if len(known) < 2:
        return values, np.zeros(len(values), bool)
    index = np.arange(len(values))
    after = np.searchsorted(known, index)
    inside = missing & (after > 0) & (after < len(known))
    gap = known[np.clip(after, 0, len(known) - 1)] - known[np.clip(after - 1, 0, None)] - 1
    fill = inside & (gap <= limit)
    return np.where(fill, np.interp(index, known, values[known]), values), fill
