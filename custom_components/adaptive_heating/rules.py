"""Fallback rules, used until the model has proved itself and whenever it is unavailable.

They learn two numbers from ordinary heating cycles: how fast the room warms up, and how far it keeps rising after the
heat source stops because the radiator is still warm.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

DEAD_TIME = 15  # minutes before the room reacts
_FULL_CHARGE = 30  # minutes after which a radiator counts as fully warm
_FOLLOW = 90  # minutes the room is followed after a burn
_MAX_GAP = 1200  # seconds; a longer gap means we missed part of the cycle


@dataclass
class Learned:
    """What the rules know about the room. The defaults are cautious guesses."""

    rate: float = 1.5  # K per hour while heating, after the dead time
    after_heat: float = 0.3  # K the room still rises after a full burn
    rate_count: int = 0
    after_heat_count: int = 0

    def expected_rise(self, minutes_on: float) -> float:
        """How far the room still rises if the heat source stops now."""
        return self.after_heat * min(1.0, minutes_on / _FULL_CHARGE)

    def preheat_minutes(self, room: float, goal: float) -> float:
        """Time needed to reach `goal`, counting on the after-heat for the last part."""
        missing = goal - self.after_heat - room
        return DEAD_TIME + max(0.0, missing) / self.rate * 60


class RuleLearner:
    """Follows heating cycles, one sample at a time."""

    def __init__(self, learned: Learned | None = None) -> None:
        self.learned = learned or Learned()
        self._last: float | None = None
        self._on_since: float | None = None
        self._warm: tuple[float, float] | None = None  # time and temperature after the dead time
        self._off: tuple[float, float, float] | None = None  # time, temperature, minutes on
        self._peak = 0.0

    def as_dict(self) -> dict:
        """State to store. A running cycle is not kept: a restart would spoil it."""
        return asdict(self.learned)

    def update(self, now: float, room: float | None, heating: bool, disturbed: bool = False) -> None:
        """Feed one sample. A gap, a missing value or a disturbance drops the running cycle."""
        gap = self._last is not None and now - self._last > _MAX_GAP
        self._last = now
        if room is None or disturbed or gap:
            self._on_since = self._warm = self._off = None
            return
        if heating:
            if self._off:
                self._finish_after_heat(now)
                self._on_since = now
            elif self._on_since is None and self._warm is None:
                self._on_since = now
            if self._on_since and self._warm is None and now - self._on_since >= DEAD_TIME * 60:
                self._warm = (now, room)
            return
        if self._on_since is not None:
            self._finish_rate(now, room)
            self._off = (now, room, (now - self._on_since) / 60)
            self._peak = room
            self._on_since = self._warm = None
        elif self._off:
            self._peak = max(self._peak, room)
            if now - self._off[0] >= _FOLLOW * 60:
                self._finish_after_heat(now)

    def _finish_rate(self, now: float, room: float) -> None:
        if not self._warm:
            return
        hours = (now - self._warm[0]) / 3600
        if hours < 0.25:
            return
        rate = (room - self._warm[1]) / hours
        if 0.2 <= rate <= 8:
            weight = 0.5 if self.learned.rate_count < 3 else 0.25
            self.learned.rate = round((1 - weight) * self.learned.rate + weight * rate, 3)
            self.learned.rate_count += 1

    def _finish_after_heat(self, now: float) -> None:
        off_at, room_at_off, minutes_on = self._off
        self._off = None
        if minutes_on < 25 or now - off_at < 45 * 60:
            return
        rise = (self._peak - room_at_off) / min(1.0, minutes_on / _FULL_CHARGE)
        rise = min(1.5, max(0.0, rise))
        self.learned.after_heat = round(0.7 * self.learned.after_heat + 0.3 * rise, 3)
        self.learned.after_heat_count += 1
