"""Choose when to heat: try a few hundred single burns on the model and take the cheapest.

A plan is "wait s minutes, then heat d minutes". It is made again every five minutes, so only its first step counts.
Costs are in minutes of heating.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise

import numpy as np

STEP = 5
HOLD_HORIZON = 150  # minutes looked ahead while holding a temperature
AFTER_RISE = 60  # minutes past the start of a warmer block that count: too short and staying cold looks cheap

_STARTS = [0, 5, 10, 15, 20, 30, 45, 60, 75, 90, 105, 120, 135, 150, 165, 180, 210, 240, 270, 300, 330]
_LENGTHS = [5, 10, 15, 20, 25, 30, 40, 50, 60, 75, 90, 105, 120, 150, 180, 210, 240, 300, 360]
_COST_START = 8.0  # one extra start of the heat source
_COST_TOO_COLD = 600.0  # per K*h below the lower bound
_COST_TOO_WARM = 400.0  # per K*h above the upper bound
_COST_WARMTH = 3.0  # per K*h of room temperature: a warmer room loses more heat, so later warm-ups win

Targets = list[tuple[float, float]]  # (minutes from now, target); the first one is in force now


@dataclass(frozen=True)
class Plan:
    """The cheapest burn found."""

    heat_now: bool
    start: int | None  # minutes from now, None when no heating is needed
    length: int  # minutes
    lowest: float
    highest: float


def next_rise(targets: Targets) -> tuple[float, float] | None:
    """The first change to a warmer target, as (minutes from now, target)."""
    for (_, before), (minutes, target) in pairwise(targets):
        if target > before:
            return minutes, target
    return None


def horizon_minutes(targets: Targets, max_preheat: float) -> int:
    """How far to look ahead."""
    rise = next_rise(targets)
    if rise and rise[0] <= max_preheat:
        return int(math.ceil((rise[0] + AFTER_RISE) / STEP) * STEP)
    return HOLD_HORIZON


def make_plan(
    targets: Targets,
    forecast: Callable[[np.ndarray], np.ndarray],
    *,
    heating: bool,
    since_minutes: float,
    tolerance: float,
    max_overshoot: float,
    min_on: float,
    min_off: float,
    max_preheat: float,
) -> Plan | None:
    """Return the cheapest plan. `forecast` maps heating (n, steps) to temperatures (n, steps + 1)."""
    steps = horizon_minutes(targets, max_preheat) // STEP
    minutes = np.arange(steps + 1) * STEP
    changes = np.array([m for m, _ in targets])
    values = np.array([t for _, t in targets])
    wanted = values[np.clip(np.searchsorted(changes, minutes, side="right") - 1, 0, None)]
    lower = wanted - tolerance
    upper = wanted.max() + max_overshoot

    candidates = _candidates(steps, heating, since_minutes, min_on, min_off)
    heat = np.zeros((len(candidates), steps))
    for row, (start, length) in enumerate(candidates):
        heat[row, start // STEP : (start + length) // STEP] = 1
    rooms = forecast(heat)

    hours = STEP / 60
    burn = heat.sum(axis=1) * STEP
    new_start = np.array([length > 0 and not (heating and start == 0) for start, length in candidates])
    cost = (
        burn
        + _COST_START * new_start
        + _COST_TOO_COLD * np.clip(lower - rooms, 0, None)[:, 1:].sum(axis=1) * hours
        + _COST_TOO_WARM * np.clip(rooms - upper, 0, None)[:, 1:].sum(axis=1) * hours
        + _COST_WARMTH * rooms[:, 1:].sum(axis=1) * hours
    )
    cost[np.isnan(cost)] = np.inf
    best = int(np.argmin(cost))
    if not math.isfinite(cost[best]):
        return None
    start, length = candidates[best]
    return Plan(
        heat_now=length > 0 and start == 0,
        start=start if length > 0 else None,
        length=length,
        lowest=float(rooms[best, 1:].min()),
        highest=float(rooms[best, 1:].max()),
    )


def _candidates(
    steps: int, heating: bool, since_minutes: float, min_on: float, min_off: float
) -> list[tuple[int, int]]:
    """Only burns the controller would really carry out, given the minimum on and off times."""
    end = steps * STEP
    still_on = max(0.0, min_on - since_minutes) if heating else 0.0
    still_off = max(0.0, min_off - since_minutes) if not heating else min_off
    later = [
        (start, length)
        for start in _STARTS
        for length in _LENGTHS
        if start < end and length >= min_on and start >= still_off and not (heating and start == 0)
    ]
    if not heating:
        return [(0, 0), *later]
    running = [(0, length) for length in [0, *_LENGTHS] if length >= still_on]
    return running if still_on > 0 else running + later
