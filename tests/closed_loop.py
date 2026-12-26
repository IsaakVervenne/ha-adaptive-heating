"""Run the engine against the simulated room, the way the coordinator does."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from custom_components.adaptive_heating.controller import Inputs, Settings, Source
from custom_components.adaptive_heating.engine import Engine

from .house import LATITUDE, LONGITUDE, START, House

DAY = 86400
COMFORT, ECO = 20.0, 16.0
BLOCKS = ((7.0, 9.0), (17.0, 22.0))  # hours of the day at the comfort temperature


def targets_at(time: float) -> list[tuple[float, float]]:
    """The day schedule as (minutes from now, target)."""
    hour = (time - START) % DAY / 3600
    changes = [(h + 24 * d, t) for d in range(2) for begin, end in BLOCKS for h, t in ((begin, COMFORT), (end, ECO))]
    current = COMFORT if any(begin <= hour < end for begin, end in BLOCKS) else ECO
    return [(0.0, current), *(((h - hour) * 60, t) for h, t in changes if h > hour)]


@dataclass
class Result:
    """What happened, one row per five minutes."""

    time: list[float] = field(default_factory=list)
    room: list[float] = field(default_factory=list)
    target: list[float] = field(default_factory=list)
    heat: list[bool] = field(default_factory=list)
    outdoor: list[float] = field(default_factory=list)
    source: list[Source] = field(default_factory=list)
    reason: list[str] = field(default_factory=list)
    switches: list[float] = field(default_factory=list)
    errors: list[float | None] = field(default_factory=list)

    def between(self, first_day: float, last_day: float) -> list[int]:
        """Row numbers in a period."""
        return [i for i, t in enumerate(self.time) if first_day <= (t - START) / DAY < last_day]


def run(
    engine: Engine,
    house: House,
    days: float,
    read: Callable[[House], float | None] = lambda house: house.sensor,
    heating: bool = False,
    learn_model: bool = True,
) -> Result:
    """Closed loop for some days."""
    result = Result()
    since = house.time - 3600
    on_seconds = 0
    end = house.time + days * DAY
    while house.time < end:
        now = house.time
        room = read(house)
        engine.record(now, room, house.outdoor, on_seconds / 300, disturbed=False)
        targets = targets_at(now)
        since_minutes = (now - since) / 60
        if learn_model and (now - START) % DAY == 3 * 3600:
            fitted = engine.fit(engine.series())
            if fitted is not None:
                engine.params = fitted
        if engine.params is not None:
            engine.forecast = engine.make_forecast(engine.series(), engine.params, now, targets, heating, since_minutes)
        decision = engine.decide(
            Inputs(
                now=now,
                room=room,
                targets=targets,
                heating=heating,
                since_minutes=since_minutes,
                sudden_drop=engine.log.dropping(),
            )
        )
        if decision.heat != heating:
            heating, since = decision.heat, now
            result.switches.append(now)
        for column, value in zip(
            (result.time, result.room, result.target, result.heat, result.outdoor, result.source, result.reason),
            (now, house.room, targets[0][1], heating, house.outdoor, decision.source, decision.reason),
            strict=True,
        ):
            column.append(value)
        result.errors.append(engine.forecast.error if engine.forecast else None)
        for _ in range(5):
            house.step(heating)
        on_seconds = 300 if heating else 0
    return result


def new_engine(**settings: float) -> Engine:
    """An engine at the simulated place."""
    return Engine(LATITUDE, LONGITUDE, Settings(**settings), max_model_error=0.35)
