"""Fill the log from the recorder, so a new entry does not start from nothing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

import numpy as np
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.recorder import get_instance

from .model import STEP_SECONDS

DAYS = 10
_HOLD = 4 * 3600  # seconds a value stays valid without a change: a room can be steady for hours

Reader = Callable[[State], float | None]


async def async_read_history(
    hass: HomeAssistant, now: datetime, wanted: list[tuple[str | None, Reader]]
) -> tuple[int, list[np.ndarray]] | None:
    """Return the first grid number and one column per wanted entity: room, outdoor, heat. None without a recorder."""
    if "recorder" not in hass.config.components:
        return None
    from homeassistant.components.recorder.history import state_changes_during_period

    start = now - timedelta(days=DAYS)

    def read() -> list[list[State]]:
        return [
            state_changes_during_period(hass, start, now, entity_id).get(entity_id, []) if entity_id else []
            for entity_id, _ in wanted
        ]

    histories = await get_instance(hass).async_add_executor_job(read)
    first = int(start.timestamp() // STEP_SECONDS) + 1
    steps = int(now.timestamp() // STEP_SECONDS) - first
    changes = [
        [(state.last_updated.timestamp(), reader(state)) for state in states]
        for states, (_, reader) in zip(histories, wanted, strict=True)
    ]
    return first, resample(changes, first, steps)


def resample(changes: list[list[tuple[float, float | None]]], first: int, steps: int) -> list[np.ndarray]:
    """Put room, outdoor and heat on the grid. Heat becomes the share of the five minutes before each moment."""
    grid = (first + np.arange(steps)) * float(STEP_SECONDS)
    room, outdoor, heat = changes
    minutes = (grid[:, None] - 60 * np.arange(5)[None, ::-1] - 30).ravel()
    return [
        _value_at(room, grid, _HOLD),
        _value_at(outdoor, grid, _HOLD),
        _value_at(heat, minutes, np.inf).reshape(steps, 5).mean(axis=1),
    ]


def _value_at(changes: list[tuple[float, float | None]], moments: np.ndarray, hold: float) -> np.ndarray:
    if not changes:
        return np.full(len(moments), np.nan)
    times = np.array([moment for moment, _ in changes])
    values = np.array([np.nan if value is None else value for _, value in changes], float)
    index = np.searchsorted(times, moments, side="right") - 1
    known = (index >= 0) & (moments - times[np.clip(index, 0, None)] <= hold)
    return np.where(known, values[np.clip(index, 0, None)], np.nan)
